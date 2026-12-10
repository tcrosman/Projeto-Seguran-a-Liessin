"""Regressão dos achados N1, N2 e N4 — exige PostgreSQL descartável local.

Cada teste falharia no código original (commit 5726ad8) e passa após a correção.
"""
import os
import re
import secrets
import tempfile
import unittest
from datetime import timedelta
from urllib.parse import urlparse

from werkzeug.security import generate_password_hash

STRONG = 'Kp9wzLmq2vd!X'


class PasswordPolicyTests(unittest.TestCase):
    """N4 (parte): a política recusa senhas previsíveis. Não precisa de banco."""

    def test_rejeita_senhas_fracas_e_previsiveis(self):
        from app.schemas.user_schema import UserSchema
        fracas = [
            'Senha@123456',     # usada na demonstração do achado
            'NovaSenha@123456',
            'Password1!',
            'Liessin2024!',
            'Escola@2026!',
            'SecureEdu#99',
            'Curta1!a',          # < 12
            'aaaaaaaaaaaaA1',    # sem caractere especial
            'semmaiuscula1!x',   # sem maiúscula
        ]
        for pw in fracas:
            self.assertIsNotNone(UserSchema._check_password_strength(pw),
                                 f'deveria recusar: {pw!r}')

    def test_aceita_senha_forte(self):
        from app.schemas.user_schema import UserSchema
        for pw in ('Kp9wzLmq2vd!X', 'Zr4xQpm7Lv2#W', 'Vx8$tLmnq3Pd'):
            self.assertIsNone(UserSchema._check_password_strength(pw),
                              f'deveria aceitar: {pw!r}')


class AchadosDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.getenv('SECUREEDU_TEST_DATABASE_URL', '')
        parsed = urlparse(url)
        if (os.getenv('APP_ENV') != 'test' or parsed.hostname not in {'localhost', '127.0.0.1'}
                or parsed.path != '/secureedu_test'):
            raise unittest.SkipTest('Requer PostgreSQL descartável local secureedu_test')
        os.environ['DATABASE_URL'] = url
        os.environ['DATABASE_SSLMODE'] = 'disable'
        os.environ['SECRET_KEY'] = secrets.token_hex(32)
        os.environ['BASE_URL'] = 'http://localhost:8002'
        os.environ['SESSION_COOKIE_SECURE'] = 'false'
        os.environ['SCHOOL_DIRECTORY_MODE'] = 'demo'
        cls.tmp = tempfile.TemporaryDirectory(prefix='secureedu-achados-')
        os.environ['UPLOAD_FOLDER'] = cls.tmp.name
        from app import create_app
        from app.core.database import get_db
        cls.get_db = staticmethod(get_db)
        cls.app = create_app()
        cls.app.config['TESTING'] = True

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, 'tmp'):
            cls.tmp.cleanup()

    def setUp(self):
        with self.get_db() as c:
            c.execute("""TRUNCATE saidas, solicitacoes_saida, vinculos_pais_alunos, tokens_2fa,
                tokens_2fa_equipe, reset_tokens, reset_tokens_pais, auth_attempts, logs_alunos,
                responsaveis, usuarios, alunos RESTART IDENTITY CASCADE""")
        self.hash = generate_password_hash(STRONG, method='pbkdf2:sha256')
        # Isola o diretório de uploads entre testes (fotos/documentos criados por
        # um teste não devem vazar para outro, já que o tmp é da classe).
        for sub in ('photos', 'documents'):
            d = os.path.join(self.tmp.name, sub)
            if os.path.isdir(d):
                for f in os.listdir(d):
                    try:
                        os.remove(os.path.join(d, f))
                    except OSError:
                        pass

    # ----- helpers -----
    def mk_admin(self):
        u = f'admin_{secrets.token_hex(3)}'
        with self.get_db() as c:
            c.execute("INSERT INTO usuarios (username,password,role,email) VALUES (%s,%s,'admin',%s)",
                      (u, self.hash, f'{u}@x.test'))
        return u

    def mk_student(self):
        with self.get_db() as c:
            return c.execute("INSERT INTO alunos (nome,turma,serie) VALUES ('Aluno','A','1º ano EF') RETURNING id").fetchone()['id']

    def mk_parent(self, email, status='aprovado'):
        with self.get_db() as c:
            return c.execute("INSERT INTO responsaveis (email,nome,password_hash,status) VALUES (%s,'Resp',%s,%s) RETURNING id",
                             (email, self.hash, status)).fetchone()['id']

    def link(self, pid, sid):
        with self.get_db() as c:
            c.execute("INSERT INTO vinculos_pais_alunos (responsavel_id,aluno_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (pid, sid))

    def login(self, username):
        """Login da equipe. admin/básico passam por 2FA (N4): o helper captura o
        código enviado por e-mail e conclui a verificação. (vigia entra direto,
        mas este helper só é usado para admin/básico.)"""
        from unittest.mock import patch
        cl = self.app.test_client()
        tok = self.csrf(cl, '/')
        emails = []

        def _cap(to, assunto, html):
            emails.append(html)
            return True

        with patch('app.core.mailer.enviar_email', side_effect=_cap):
            resp = cl.post('/', data={'csrf_token': tok, 'u': username, 's': STRONG})
        if (resp.location or '').endswith('/verificar'):
            codigo = re.search(r'>(\d{6})</div>', ' '.join(emails)).group(1)
            cl.post('/verificar', data={'csrf_token': self.csrf(cl, '/verificar'), 'codigo': codigo})
        return cl

    def csrf(self, cl, path):
        return re.search(r'name="csrf_token" value="([^"]+)"', cl.get(path).get_data(as_text=True)).group(1)

    def new_request(self, pid, sid, status='aguardando'):
        from app.core.clock import school_now
        with self.get_db() as c:
            return c.execute("""INSERT INTO solicitacoes_saida
                (responsavel_id,aluno_id,data_solicitada,horario_solicitado,motivo,tipo_saida,acompanhante,status)
                VALUES (%s,%s,%s,'12:00','Consulta','acompanhado','Resp',%s) RETURNING id""",
                (pid, sid, (school_now()+timedelta(days=2)).strftime('%Y-%m-%d'), status)).fetchone()['id']

    # ----- N1 -----
    def test_n1_nao_aprova_solicitacao_de_conta_bloqueada(self):
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        req = self.new_request(pid, sid)
        with self.get_db() as c:
            c.execute("UPDATE responsaveis SET status='bloqueado' WHERE id=%s", (pid,))
        admin = self.login(admin_u)
        admin.post(f'/admin/solicitacoes/{req}/aprovar', data={'csrf_token': self.csrf(admin, '/admin/solicitacoes')})
        with self.get_db() as c:
            st = c.execute("SELECT status FROM solicitacoes_saida WHERE id=%s", (req,)).fetchone()['status']
            n = c.execute("SELECT COUNT(*) n FROM saidas WHERE solicitacao_id=%s", (req,)).fetchone()['n']
        self.assertEqual(st, 'aguardando')   # não foi aprovada
        self.assertEqual(n, 0)               # nenhuma ordem foi para a portaria

    def test_n1_nao_aprova_apos_vinculo_revogado(self):
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        req = self.new_request(pid, sid)
        with self.get_db() as c:
            c.execute("DELETE FROM vinculos_pais_alunos WHERE responsavel_id=%s", (pid,))
        admin = self.login(admin_u)
        admin.post(f'/admin/solicitacoes/{req}/aprovar', data={'csrf_token': self.csrf(admin, '/admin/solicitacoes')})
        with self.get_db() as c:
            st = c.execute("SELECT status FROM solicitacoes_saida WHERE id=%s", (req,)).fetchone()['status']
            n = c.execute("SELECT COUNT(*) n FROM saidas WHERE solicitacao_id=%s", (req,)).fetchone()['n']
        self.assertEqual(st, 'aguardando')
        self.assertEqual(n, 0)

    def test_n1_bloquear_cancela_pendencias(self):
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        req = self.new_request(pid, sid, status='aprovado')
        with self.get_db() as c:
            c.execute("""INSERT INTO saidas (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status,solicitacao_id)
                VALUES (%s,CURRENT_DATE::text,'12:00','x','y','acompanhado','pendente',%s)""", (sid, req))
            aguardando = self.new_request(pid, sid)  # outra, ainda aguardando
        admin = self.login(admin_u)
        admin.post(f'/admin/responsaveis/{pid}/bloquear', data={'csrf_token': self.csrf(admin, '/admin/responsaveis')})
        with self.get_db() as c:
            saida_st = c.execute("SELECT status FROM saidas WHERE solicitacao_id=%s", (req,)).fetchone()['status']
            sol_st = c.execute("SELECT status FROM solicitacoes_saida WHERE id=%s", (aguardando,)).fetchone()['status']
        self.assertEqual(saida_st, 'nao_realizada')  # portaria não libera mais
        self.assertEqual(sol_st, 'cancelado')

    # ----- N2 -----
    def test_n2_pendencia_antiga_aparece_apesar_do_limite(self):
        from app.core.clock import school_now
        from datetime import datetime
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        base = datetime(2026, 1, 1, 8, 0, 0)
        day = (school_now()+timedelta(days=2)).strftime('%Y-%m-%d')
        with self.get_db() as c:
            pend = c.execute("""INSERT INTO solicitacoes_saida
                (responsavel_id,aluno_id,data_solicitada,horario_solicitado,motivo,status,criado_em)
                VALUES (%s,%s,%s,'12:00','PENDENTE ANTIGA','aguardando',%s) RETURNING id""",
                (pid, sid, day, base)).fetchone()['id']
            for i in range(205):  # muito além do limite do histórico
                c.execute("""INSERT INTO solicitacoes_saida
                    (responsavel_id,aluno_id,data_solicitada,horario_solicitado,motivo,status,criado_em)
                    VALUES (%s,%s,%s,'12:00','revisada','rejeitado',%s)""",
                    (pid, sid, day, base + timedelta(seconds=i+1)))
        admin = self.login(admin_u)
        html = admin.get('/admin/solicitacoes').get_data(as_text=True)
        self.assertIn('PENDENTE ANTIGA', html)
        self.assertIn(f'/admin/solicitacoes/{pend}/aprovar', html)

    # ----- N6 -----
    def _saida_pendente(self, sid, horario='12:00', solic=None):
        from app.core.clock import school_now
        day = (school_now() + timedelta(days=2)).strftime('%Y-%m-%d')
        with self.get_db() as c:
            return c.execute("""INSERT INTO saidas
                (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status,solicitacao_id)
                VALUES (%s,%s,%s,'orig','resp orig','sozinho','pendente',%s) RETURNING id""",
                (sid, day, horario, solic)).fetchone()['id']

    def test_n6_edicao_rejeita_dados_invalidos(self):
        admin_u = self.mk_admin(); sid = self.mk_student()
        ex = self._saida_pendente(sid, horario='12:00')
        admin = self.login(admin_u)
        admin.post(f'/editar_saida/{ex}', data={
            'csrf_token': self.csrf(admin, f'/editar_saida/{ex}'),
            'horario': '99:99', 'motivo': 'm', 'responsavel_escola': 'r',
            'tipo_saida': 'TIPO_INVALIDO', 'acompanhante': ''})
        with self.get_db() as c:
            row = c.execute("SELECT horario,tipo_saida FROM saidas WHERE id=%s", (ex,)).fetchone()
        self.assertEqual(row['tipo_saida'], 'sozinho')   # não aceitou tipo inválido
        self.assertEqual(row['horario'], '12:00')        # não aceitou horário impossível

    def test_n6_edicao_sincroniza_solicitacao_e_audita(self):
        from app.core.clock import school_now
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        req = self.new_request(pid, sid, status='aprovado')
        ex = self._saida_pendente(sid, horario='12:00', solic=req)
        novo_h = (school_now() + timedelta(days=2))
        admin = self.login(admin_u)
        admin.post(f'/editar_saida/{ex}', data={
            'csrf_token': self.csrf(admin, f'/editar_saida/{ex}'),
            'horario': '15:30', 'motivo': 'motivo novo', 'responsavel_escola': 'portaria',
            'tipo_saida': 'acompanhado', 'acompanhante': 'Tia'})
        with self.get_db() as c:
            sol = c.execute("SELECT horario_solicitado,motivo FROM solicitacoes_saida WHERE id=%s", (req,)).fetchone()
            nlog = c.execute("SELECT COUNT(*) n FROM logs_alunos WHERE aluno_id=%s AND acao='EDITOU_SAIDA'", (sid,)).fetchone()['n']
        self.assertEqual(sol['horario_solicitado'], '15:30')   # solicitação sincronizada
        self.assertEqual(sol['motivo'], 'motivo novo')
        self.assertGreaterEqual(nlog, 1)                       # auditoria registrada

    # ----- N10 -----
    def test_n10_solicitacao_aguardando_vencida_expira(self):
        from app.core.clock import school_now
        import maintenance
        sid = self.mk_student(); pid = self.mk_parent('p@x.test'); self.link(pid, sid)
        with self.get_db() as c:
            req = c.execute("""INSERT INTO solicitacoes_saida
                (responsavel_id,aluno_id,data_solicitada,horario_solicitado,motivo,status)
                VALUES (%s,%s,%s,'12:00','antiga','aguardando') RETURNING id""",
                (pid, sid, (school_now()-timedelta(days=3)).strftime('%Y-%m-%d'))).fetchone()['id']
        maintenance.main()
        with self.get_db() as c:
            st = c.execute("SELECT status FROM solicitacoes_saida WHERE id=%s", (req,)).fetchone()['status']
        self.assertEqual(st, 'expirada')

    # ----- N14 -----
    def test_n14_sem_arquivo_orfao_quando_recusada(self):
        from app.core.clock import school_now
        import io
        admin_u = self.mk_admin(); sid = self.mk_student()
        day = (school_now() + timedelta(days=2)).strftime('%Y-%m-%d')
        with self.get_db() as c:
            c.execute("""INSERT INTO saidas (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status)
                VALUES (%s,%s,'10:00','x','y','sozinho','pendente')""", (sid, day))
        admin = self.login(admin_u)
        pdf = io.BytesIO(b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n')
        admin.post('/registrar_saida', data={
            'csrf_token': self.csrf(admin, '/registrar_saida'), 'aluno_id': str(sid),
            'data_saida': day, 'horario': '11:00', 'motivo': 'm', 'responsavel_escola': 'r',
            'tipo_saida': 'sozinho', 'documento': (pdf, 'atestado.pdf')},
            content_type='multipart/form-data')
        docs_dir = os.path.join(self.tmp.name, 'documents')
        n_files = len(os.listdir(docs_dir)) if os.path.isdir(docs_dir) else 0
        with self.get_db() as c:
            refs = c.execute("SELECT COUNT(*) n FROM saidas WHERE documento_path IS NOT NULL").fetchone()['n']
        self.assertEqual(n_files, refs)   # nenhum arquivo sem registro correspondente

    # ----- N15 -----
    def test_n15_configuracoes_usa_relogio_da_escola(self):
        from unittest.mock import patch
        from datetime import datetime
        import app.api.web as web
        admin_u = self.mk_admin(); sid = self.mk_student()
        with self.get_db() as c:
            c.execute("INSERT INTO saidas (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status) "
                      "VALUES (%s,'2030-06-01','12:00','x','y','sozinho','concluida')", (sid,))
        admin = self.login(admin_u)
        with patch.object(web, 'school_now', return_value=datetime(2030, 6, 1, 12, 0, 0)):
            page_com = admin.get('/configuracoes').get_data(as_text=True)
        with patch.object(web, 'school_now', return_value=datetime(2030, 6, 2, 12, 0, 0)):
            page_sem = admin.get('/configuracoes').get_data(as_text=True)
        # A contagem de "saídas de hoje" muda conforme o dia da escola -> depende de school_now().
        self.assertNotEqual(page_com, page_sem)

    # ----- N16 -----
    def test_n16_username_case_insensitive_unico(self):
        self.mk_admin()  # garante tabela não vazia
        with self.get_db() as c:
            c.execute("INSERT INTO usuarios (username,password,role,email) VALUES ('Caso',%s,'admin','c1@x.test')", (self.hash,))
        with self.assertRaises(Exception):
            with self.get_db() as c:
                c.execute("INSERT INTO usuarios (username,password,role,email) VALUES ('caso',%s,'basico','c2@x.test')", (self.hash,))

    # ----- N7 -----
    def test_n7_login_concorrente_respeita_o_limite(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        admin_u = self.mk_admin()
        N = 20
        pares = []
        for _ in range(N):
            cl = self.app.test_client()
            pares.append((cl, self.csrf(cl, '/')))
        bar = Barrier(N)

        def tentar(par):
            cl, tok = par
            bar.wait(timeout=10)
            return cl.post('/', data={'csrf_token': tok, 'u': admin_u, 's': 'errada'}).get_data(as_text=True)

        with ThreadPoolExecutor(max_workers=N) as pool:
            bodies = list(pool.map(tentar, pares))
        bloqueadas = sum('Muitas tentativas' in b for b in bodies)
        processadas = N - bloqueadas
        self.assertLessEqual(processadas, 6)   # no máximo ~5 senhas testadas por janela
        self.assertGreaterEqual(bloqueadas, 10)

    def test_n7_cadastro_nao_inunda_administradores(self):
        from unittest.mock import patch
        import app.api.pais as pais
        with self.get_db() as c:
            c.execute("INSERT INTO usuarios (username,password,role,email) VALUES ('adm_n7',%s,'admin','adm@x.test')", (self.hash,))
        enviados = []
        def cap(to, assunto, html):
            enviados.append(assunto); return True
        with patch.object(pais, 'enviar_email', side_effect=cap):
            for i in range(8):
                cl = self.app.test_client()
                cl.post('/pais/cadastro', data={'csrf_token': self.csrf(cl, '/pais/cadastro'),
                        'nome': 'Resp', 'email': f'spam{i}@x.test', 'senha': STRONG, 'confirmar': STRONG})
        avisos = [a for a in enviados if 'aprova' in a.lower()]
        self.assertLessEqual(len(avisos), 1)   # throttle: no máximo 1 aviso por janela

    # ----- N8 -----
    def test_n8_acoes_admin_geram_auditoria(self):
        admin_u = self.mk_admin()
        pid = self.mk_parent('pend@x.test', status='pendente')
        admin = self.login(admin_u)
        admin.post('/novo', data={'csrf_token': self.csrf(admin, '/novo'),
                   'u': 'novousuario1', 's': STRONG, 'r': 'basico', 'e': 'nu@x.test'})
        admin.post(f'/admin/responsaveis/{pid}/aprovar',
                   data={'csrf_token': self.csrf(admin, '/admin/responsaveis')})
        with self.get_db() as c:
            criou = c.execute("SELECT COUNT(*) n FROM auditoria WHERE acao='CRIOU_USUARIO'").fetchone()['n']
            aprovou = c.execute("SELECT COUNT(*) n FROM auditoria WHERE acao='APROVOU_RESPONSAVEL'").fetchone()['n']
        self.assertGreaterEqual(criou, 1)
        self.assertGreaterEqual(aprovou, 1)

    def test_n8_login_falho_nao_registra_usuario_digitado(self):
        from unittest.mock import patch
        import app.api.web as web
        self.mk_admin()
        segredo = 'TEXTOQUEPODESERSENHA123'
        cl = self.app.test_client()
        with patch.object(web, 'log_operacao') as spy:
            cl.post('/', data={'csrf_token': self.csrf(cl, '/'), 'u': segredo, 's': 'x'})
        registrado = ' '.join(str(a) for call in spy.call_args_list for a in call.args)
        self.assertNotIn(segredo, registrado)   # o texto digitado não vai para o log

    # ----- N4 (2FA da equipe) -----
    def _login_pede_codigo(self, cl, username, senha=STRONG):
        """POST das credenciais; devolve (resposta, código 2FA capturado do e-mail)."""
        from unittest.mock import patch
        tok = self.csrf(cl, '/')
        emails = []

        def _cap(to, assunto, html):
            emails.append(html)
            return True

        with patch('app.core.mailer.enviar_email', side_effect=_cap):
            resp = cl.post('/', data={'csrf_token': tok, 'u': username, 's': senha})
        m = re.search(r'>(\d{6})</div>', ' '.join(emails)) if emails else None
        return resp, (m.group(1) if m else None)

    def test_n4_senha_correta_sozinha_nao_loga(self):
        admin_u = self.mk_admin()
        cl = self.app.test_client()
        resp, codigo = self._login_pede_codigo(cl, admin_u)
        self.assertEqual(resp.location, '/verificar')   # redireciona ao 2FA
        self.assertIsNotNone(codigo)                     # código foi enviado
        # Sem concluir o 2FA, a sessão não dá acesso a rota protegida
        self.assertEqual(cl.get('/inicio').location, '/')
        with cl.session_transaction() as s:
            self.assertNotIn('user_id', s)

    def test_n4_codigo_errado_nao_loga_correto_loga(self):
        admin_u = self.mk_admin()
        cl = self.app.test_client()
        resp, codigo = self._login_pede_codigo(cl, admin_u)
        self.assertEqual(resp.location, '/verificar')
        errado = '000000' if codigo != '000000' else '111111'
        cl.post('/verificar', data={'csrf_token': self.csrf(cl, '/verificar'), 'codigo': errado})
        self.assertEqual(cl.get('/inicio').location, '/')          # código errado não entra
        cl.post('/verificar', data={'csrf_token': self.csrf(cl, '/verificar'), 'codigo': codigo})
        self.assertEqual(cl.get('/inicio').status_code, 200)       # código correto entra

    def test_n4_basico_tambem_exige_2fa(self):
        basico_u = self.mk_basico()
        cl = self.app.test_client()
        resp, codigo = self._login_pede_codigo(cl, basico_u)
        self.assertEqual(resp.location, '/verificar')
        self.assertIsNotNone(codigo)

    def test_n4_vigia_entra_sem_2fa(self):
        u = f'vigia_{secrets.token_hex(3)}'
        with self.get_db() as c:
            c.execute("INSERT INTO usuarios (username,password,role,email) VALUES (%s,%s,'vigia',%s)",
                      (u, self.hash, f'{u}@x.test'))
        cl = self.app.test_client()
        resp = cl.post('/', data={'csrf_token': self.csrf(cl, '/'), 'u': u, 's': STRONG})
        self.assertEqual(resp.location, '/inicio')   # vigia (portaria) entra direto
        with cl.session_transaction() as s:
            self.assertEqual(s.get('role'), 'vigia')

    # ----- N9 -----
    def _xlsx(self, registros):
        import io
        import pandas as pd
        buf = io.BytesIO()
        pd.DataFrame(registros).to_excel(buf, index=False)
        buf.seek(0)
        return buf

    def _png(self):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGB', (8, 8), (10, 120, 200)).save(buf, format='PNG')
        buf.seek(0)
        return buf

    def _importar(self, admin, registros, fotos=None):
        data = {'csrf_token': self.csrf(admin, '/cadastro_massa'),
                'arquivo_excel': (self._xlsx(registros), 'alunos.xlsx')}
        if fotos:
            data['fotos'] = fotos
        return admin.post('/cadastro_massa', data=data, content_type='multipart/form-data')

    def test_n9_importacao_nao_grava_nan_nem_turma_flutuante(self):
        admin = self.login(self.mk_admin())
        # Uma célula vazia (responsaveis) e a coluna turma com um vazio -> no código
        # original a célula vazia vira "nan" e a turma numérica vira "5.0".
        self._importar(admin, [
            {'nome': 'Ana Lima', 'turma': 5, 'serie': '1º ano EF', 'responsaveis': None},
            {'nome': 'Bia Souza', 'turma': None, 'serie': '1º ano EF', 'responsaveis': 'Mãe'},
        ])
        with self.get_db() as c:
            ana = c.execute("SELECT turma, responsaveis FROM alunos WHERE nome='Ana Lima'").fetchone()
        self.assertIsNotNone(ana)
        self.assertEqual(ana['turma'], '5')                        # não "5.0"
        self.assertEqual((ana['responsaveis'] or ''), '')          # não "nan"

    def test_n9_reimportacao_nao_duplica(self):
        admin = self.login(self.mk_admin())
        reg = [{'nome': 'Bruno Sá', 'turma': 'A', 'serie': '1º ano EF', 'responsaveis': 'Mãe'}]
        self._importar(admin, reg)
        self._importar(admin, reg)   # mesma planilha de novo
        with self.get_db() as c:
            n = c.execute("SELECT COUNT(*) n FROM alunos WHERE nome='Bruno Sá'").fetchone()['n']
        self.assertEqual(n, 1)       # reimportar não duplica

    def test_n9_foto_nao_vai_para_homonimo(self):
        admin = self.login(self.mk_admin())
        reg = [
            {'nome': 'João Silva', 'turma': 'A', 'serie': '1º ano EF', 'responsaveis': ''},
            {'nome': 'João Silva', 'turma': 'B', 'serie': '1º ano EF', 'responsaveis': ''},
        ]
        self._importar(admin, reg, fotos=(self._png(), 'João Silva.png'))
        with self.get_db() as c:
            rows = c.execute("SELECT foto_path FROM alunos WHERE nome='João Silva'").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['foto_path'] is None for r in rows))  # foto ambígua não é atribuída

    def test_n9_cadastro_individual_recusa_serie_invalida(self):
        admin = self.login(self.mk_admin())
        admin.post('/cadastro_massa', data={
            'csrf_token': self.csrf(admin, '/cadastro_massa'),
            'nome': 'Caio Melo', 'turma': 'A', 'serie': 'serie inexistente',
            'responsaveis': 'Pai'})
        with self.get_db() as c:
            n = c.execute("SELECT COUNT(*) n FROM alunos WHERE nome='Caio Melo'").fetchone()['n']
        self.assertEqual(n, 0)   # série inválida não cadastra

    # ----- N11 -----
    def _parent_client(self, pid, email):
        os.environ['SCHOOL_DEMO_EMAILS'] = email
        cl = self.app.test_client()
        with cl.session_transaction() as s:
            s['pai_id'] = pid
            s['pai_email'] = email
            s['auth_version'] = 0
        return cl

    def _saida_de_solicitacao(self, pid, sid, acomp):
        from app.core.clock import school_now
        day = (school_now() + timedelta(days=1)).strftime('%Y-%m-%d')
        with self.get_db() as c:
            req = c.execute("""INSERT INTO solicitacoes_saida
                (responsavel_id,aluno_id,data_solicitada,horario_solicitado,motivo,tipo_saida,acompanhante,status)
                VALUES (%s,%s,%s,'12:00','Consulta','acompanhado',%s,'aprovado') RETURNING id""",
                (pid, sid, day, acomp)).fetchone()['id']
            c.execute("""INSERT INTO saidas
                (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,acompanhante,status,solicitacao_id)
                VALUES (%s,%s,'12:00','Consulta','portaria','acompanhado',%s,'concluida',%s)""",
                (sid, day, acomp, req))
        return req

    def test_n11_responsavel_nao_ve_acompanhante_do_outro(self):
        sid = self.mk_student()
        pa = self.mk_parent('paia@x.test'); pb = self.mk_parent('paib@x.test')
        self.link(pa, sid); self.link(pb, sid)
        self._saida_de_solicitacao(pa, sid, 'TIO DO PAI A')
        # Pai B (mesmo aluno) NÃO deve ver o acompanhante escolhido pelo pai A
        cb = self._parent_client(pb, 'paib@x.test')
        body_b = cb.get(f'/pais/historico/{sid}').get_data(as_text=True)
        self.assertNotIn('TIO DO PAI A', body_b)
        # Pai A, que solicitou, continua vendo o próprio acompanhante
        ca = self._parent_client(pa, 'paia@x.test')
        body_a = ca.get(f'/pais/historico/{sid}').get_data(as_text=True)
        self.assertIn('TIO DO PAI A', body_a)

    # ----- N12 -----
    def mk_basico(self):
        u = f'basico_{secrets.token_hex(3)}'
        with self.get_db() as c:
            c.execute("INSERT INTO usuarios (username,password,role,email) VALUES (%s,%s,'basico',%s)",
                      (u, self.hash, f'{u}@x.test'))
        return u

    def _saida_com_documento(self):
        from app.core.clock import school_now
        sid = self.mk_student()
        rel = 'documents/atestado_teste.pdf'
        docs = os.path.join(self.tmp.name, 'documents')
        os.makedirs(docs, exist_ok=True)
        with open(os.path.join(docs, 'atestado_teste.pdf'), 'wb') as f:
            f.write(b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n')
        day = school_now().strftime('%Y-%m-%d')
        with self.get_db() as c:
            c.execute("""INSERT INTO saidas
                (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status,documento_path)
                VALUES (%s,%s,'12:00','Atestado','portaria','sozinho','pendente',%s)""",
                (sid, day, rel))
        return rel

    def test_n12_basico_nao_acessa_documentos(self):
        rel = self._saida_com_documento()
        basico = self.login(self.mk_basico())
        resp = basico.get(f'/uploads/{rel}')
        self.assertEqual(resp.status_code, 403)   # Básico não baixa atestados

    def test_n12_avancado_ainda_acessa_documentos(self):
        rel = self._saida_com_documento()
        admin = self.login(self.mk_admin())
        resp = admin.get(f'/uploads/{rel}')
        self.assertEqual(resp.status_code, 200)   # Avançado mantém o acesso

    # ----- N5 -----
    def test_n5_logout_equipe_invalida_cookie_antigo(self):
        """Após o logout da equipe, um cookie capturado antes dele não loga mais."""
        admin = self.login(self.mk_admin())
        self.assertEqual(admin.get('/inicio').status_code, 200)   # está logado
        roubado = admin.get_cookie('session').value               # cópia do cookie
        admin.post('/logout', data={'csrf_token': self.csrf(admin, '/inicio')})
        atacante = self.app.test_client()
        atacante.set_cookie('session', roubado)                   # reusa o cookie
        resp = atacante.get('/inicio')
        self.assertNotEqual(resp.status_code, 200)                # sessão rejeitada
        self.assertTrue((resp.location or '').endswith('/'))      # volta ao login

    def test_n5_logout_pai_invalida_auth_version(self):
        """O logout do responsável incrementa auth_version (invalida cookies vivos)."""
        pid = self.mk_parent('p@x.test')
        cl = self.app.test_client()
        tok = self.csrf(cl, '/pais/login')          # semeia o csrf na sessão anônima
        with cl.session_transaction() as s:
            s['pai_id'] = pid
            s['pai_email'] = 'p@x.test'
            s['pai_nome'] = 'Resp'
            s['auth_version'] = 0
        cl.post('/pais/logout', data={'csrf_token': tok})
        with self.get_db() as c:
            av = c.execute("SELECT auth_version FROM responsaveis WHERE id=%s", (pid,)).fetchone()['auth_version']
        self.assertEqual(av, 1)                     # original: continuava 0

    # ----- ProxyFix (J) — habilita o limite por IP real do N7 -----
    def _app_proxy(self, hops):
        """Cria uma instância do app com TRUST_PROXY_HOPS=<hops> e uma rota de
        diagnóstico que devolve o IP visto (request.remote_addr)."""
        from flask import request as flask_request
        from app import create_app
        prev = os.environ.get('TRUST_PROXY_HOPS')
        os.environ['TRUST_PROXY_HOPS'] = str(hops)
        try:
            app = create_app()
        finally:
            if prev is None:
                os.environ.pop('TRUST_PROXY_HOPS', None)
            else:
                os.environ['TRUST_PROXY_HOPS'] = prev
        app.config['TESTING'] = True
        app.add_url_rule('/__ip__', '__ip__', lambda: flask_request.remote_addr or '')
        return app

    def test_proxyfix_usa_ip_real_quando_confia_no_proxy(self):
        app = self._app_proxy(1)   # um proxy à frente (ex.: Nginx)
        r = app.test_client().get('/__ip__', headers={'X-Forwarded-For': '203.0.113.9'})
        self.assertEqual(r.get_data(as_text=True), '203.0.113.9')   # IP real do cliente

    def test_proxyfix_ignora_forwarded_sem_proxy_confiavel(self):
        app = self._app_proxy(0)   # padrão: não confia em X-Forwarded-For
        r = app.test_client().get('/__ip__', headers={'X-Forwarded-For': '203.0.113.9'})
        self.assertEqual(r.get_data(as_text=True), '127.0.0.1')     # cabeçalho ignorado

    # ----- N17 -----
    def test_n17_run_py_da_raiz_nao_expoe_em_todas_as_interfaces(self):
        """O run.py da raiz não deve subir o servidor embutido em 0.0.0.0."""
        raiz = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), 'run.py')
        with open(raiz, encoding='utf-8-sig') as f:
            # ignora comentários: só o código que de fato faz o bind importa
            codigo = ''.join(l.split('#', 1)[0] for l in f)
        self.assertNotIn('0.0.0.0', codigo)

    # ----- N13 (pool de conexões) -----
    def _backend_pid(self):
        """Backend PID do servidor: único por conexão física; se duas chamadas
        devolvem o mesmo, a conexão foi reaproveitada."""
        with self.get_db() as c:
            return c.execute("SELECT pg_backend_pid() AS pid").fetchone()['pid']

    def test_n13_pool_reutiliza_conexao(self):
        import app.core.database as db
        # No código original não há pool nem este helper; vira no-op para que o
        # teste chegue à asserção de comportamento (que então falha: sem reuso).
        reset = getattr(db, '_reset_pool_for_tests', lambda: None)
        prev = os.environ.get('DB_POOL_SIZE')
        try:
            # com pool: chamadas sequenciais reaproveitam o mesmo backend
            os.environ['DB_POOL_SIZE'] = '3'
            reset()
            self.assertEqual(self._backend_pid(), self._backend_pid())
            # sem pool (DB_POOL_SIZE=0): cada chamada abre uma conexão nova
            os.environ['DB_POOL_SIZE'] = '0'
            reset()
            self.assertNotEqual(self._backend_pid(), self._backend_pid())
        finally:
            if prev is None:
                os.environ.pop('DB_POOL_SIZE', None)
            else:
                os.environ['DB_POOL_SIZE'] = prev
            reset()   # deixa o pool limpo para os demais testes

    # ----- Revisão do fluxo de saída: barreira final na liberação -----
    def _saida_pendente_de_pedido(self, pid, sid, dia=None):
        """Cria uma solicitação aprovada e a saída pendente correspondente (como
        a aprovação faria), para hoje por padrão, e devolve (sol_id, saida_id)."""
        from app.core.clock import school_now
        dia = dia or school_now().strftime('%Y-%m-%d')
        with self.get_db() as c:
            sol = c.execute(
                """INSERT INTO solicitacoes_saida
                   (responsavel_id,aluno_id,data_solicitada,horario_solicitado,motivo,
                    tipo_saida,acompanhante,status)
                   VALUES (%s,%s,%s,'12:00','Consulta','acompanhado','Resp','aprovado')
                   RETURNING id""",
                (pid, sid, dia)).fetchone()['id']
            saida = c.execute(
                """INSERT INTO saidas
                   (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,
                    acompanhante,status,solicitacao_id)
                   VALUES (%s,%s,'12:00','Consulta','sec','acompanhado','Resp','pendente',%s)
                   RETURNING id""",
                (sid, dia, sol)).fetchone()['id']
        return sol, saida

    def test_fluxo_liberacao_bloqueada_apos_vinculo_removido(self):
        """Vínculo removido APÓS a aprovação (sem passar pelo bloqueio): a portaria
        não pode mais liberar — a saída é marcada como não realizada."""
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        _, saida = self._saida_pendente_de_pedido(pid, sid)
        with self.get_db() as c:   # ex.: reconciliação com o cadastro escolar
            c.execute("DELETE FROM vinculos_pais_alunos WHERE responsavel_id=%s AND aluno_id=%s", (pid, sid))
        admin = self.login(admin_u)
        admin.post(f'/concluir_saida/{saida}', data={'csrf_token': self.csrf(admin, '/saidas')})
        with self.get_db() as c:
            st = c.execute("SELECT status FROM saidas WHERE id=%s", (saida,)).fetchone()['status']
        self.assertNotEqual(st, 'concluida')   # não liberou
        self.assertEqual(st, 'nao_realizada')  # barreira final marcou como não realizada

    def test_fluxo_liberacao_ok_com_vinculo_ativo(self):
        """Controle: com vínculo ativo e conta aprovada, a liberação conclui."""
        admin_u = self.mk_admin(); sid = self.mk_student(); pid = self.mk_parent('p@x.test')
        self.link(pid, sid)
        _, saida = self._saida_pendente_de_pedido(pid, sid)
        admin = self.login(admin_u)
        admin.post(f'/concluir_saida/{saida}', data={'csrf_token': self.csrf(admin, '/saidas')})
        with self.get_db() as c:
            st = c.execute("SELECT status FROM saidas WHERE id=%s", (saida,)).fetchone()['status']
        self.assertEqual(st, 'concluida')

    def test_fluxo_liberacao_direta_da_equipe_nao_depende_de_vinculo(self):
        """Saída registrada direto pela equipe (sem solicitacao_id) não tem vínculo
        de responsável e deve liberar normalmente."""
        from app.core.clock import school_now
        admin_u = self.mk_admin(); sid = self.mk_student()
        hoje = school_now().strftime('%Y-%m-%d')
        with self.get_db() as c:
            saida = c.execute(
                """INSERT INTO saidas
                   (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,acompanhante,status)
                   VALUES (%s,%s,'12:00','Retirada','sec','sozinho',NULL,'pendente')
                   RETURNING id""", (sid, hoje)).fetchone()['id']
        admin = self.login(admin_u)
        admin.post(f'/concluir_saida/{saida}', data={'csrf_token': self.csrf(admin, '/saidas')})
        with self.get_db() as c:
            st = c.execute("SELECT status FROM saidas WHERE id=%s", (saida,)).fetchone()['status']
        self.assertEqual(st, 'concluida')

    # ----- F-09: contas de demonstração precisam de e-mail para o 2FA -----
    def test_f09_contas_demo_recebem_email_distinto_para_2fa(self):
        import prepare_director_staff as pds
        emails = [pds.staff_email('diretor@gmail.com', tag) for _, _, tag in pds.ACCOUNTS]
        # sub-endereçamento: distintos, válidos e entregues na mesma caixa
        self.assertEqual(emails, ['diretor+basico@gmail.com',
                                  'diretor+avancado@gmail.com',
                                  'diretor+seguranca@gmail.com'])
        self.assertEqual(len(set(emails)), 3)
        self.assertTrue(all('@' in e and e.split('@')[0] for e in emails))
        # admin e básico (que exigem 2FA) estão entre as contas criadas
        papeis = {role for _, role, _ in pds.ACCOUNTS}
        self.assertTrue({'admin', 'basico'}.issubset(papeis))

    # ----- F-16: edição de aluno recusa série inválida -----
    def test_f16_editar_aluno_recusa_serie_invalida(self):
        admin_u = self.mk_admin(); sid = self.mk_student()   # série '1º ano EF'
        admin = self.login(admin_u)
        admin.post(f'/editar_aluno/{sid}', data={
            'csrf_token': self.csrf(admin, f'/editar_aluno/{sid}'),
            'nome': 'Aluno', 'turma': 'A', 'serie': 'serie-invalida-xyz',
        })
        with self.get_db() as c:
            serie = c.execute("SELECT serie FROM alunos WHERE id=%s", (sid,)).fetchone()['serie']
        self.assertEqual(serie, '1º ano EF')   # série inválida não é gravada

    # ----- F-10: reset de senha usa o limitador atômico (ver N7) -----
    def test_f10_reset_equipe_usa_limitador_atomico(self):
        import app.api.web as web
        from unittest.mock import patch
        admin_u = self.mk_admin()
        email = f'{admin_u}@x.test'
        enviados = []
        with patch.object(web, 'register_attempt', return_value=True), \
             patch('app.core.mailer.enviar_email', side_effect=lambda *a, **k: enviados.append(1) or True):
            cl = self.app.test_client()
            tok = self.csrf(cl, '/esqueci_senha')
            cl.post('/esqueci_senha', data={'csrf_token': tok, 'email': email})
        # Com o limitador atômico acusando bloqueio, nenhum e-mail de reset sai.
        # (No código antigo o reset não passava por register_attempt e enviaria.)
        self.assertEqual(enviados, [])

    # ----- F-01: invariantes estruturais garantidas pelo banco -----
    def _saida_direta(self, aluno_id, horario='12:00', tipo='sozinho', status='pendente',
                      data='2099-01-01'):
        with self.get_db() as c:
            c.execute("""INSERT INTO saidas
                (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status)
                VALUES (%s,%s,%s,'x','y',%s,%s)""", (aluno_id, data, horario, tipo, status))

    def test_f01_fk_recusa_saida_com_aluno_inexistente(self):
        import psycopg2
        with self.assertRaises(psycopg2.Error):   # FK saidas.aluno -> alunos
            self._saida_direta(987654321)

    def test_f01_check_recusa_status_de_saida_invalido(self):
        import psycopg2
        sid = self.mk_student()
        with self.assertRaises(psycopg2.Error):   # CHECK ck_saidas_status
            self._saida_direta(sid, status='estado_invalido')

    def test_f01_check_recusa_role_invalido(self):
        import psycopg2
        with self.assertRaises(psycopg2.Error):   # CHECK ck_usuarios_role
            with self.get_db() as c:
                c.execute("INSERT INTO usuarios (username,password,role,email) "
                          "VALUES ('u_f01','h','superusuario','u_f01@x.test')")

    def test_f01_indice_recusa_segunda_saida_pendente_mesmo_aluno_data(self):
        import psycopg2
        sid = self.mk_student()
        self._saida_direta(sid, horario='12:00')          # 1ª pendente: ok
        with self.assertRaises(psycopg2.Error):            # índice único parcial
            self._saida_direta(sid, horario='13:00')       # 2ª pendente, mesmo aluno/data

    def test_f01_cascade_exclui_dependencias_do_aluno(self):
        # FK ON DELETE CASCADE: excluir o aluno remove a saída (sem órfão).
        sid = self.mk_student()
        self._saida_direta(sid)
        with self.get_db() as c:
            c.execute("DELETE FROM alunos WHERE id=%s", (sid,))
        with self.get_db() as c:
            n = c.execute("SELECT COUNT(*) AS n FROM saidas WHERE aluno=%s", (sid,)).fetchone()['n']
        self.assertEqual(n, 0)

    def test_f01_set_null_preserva_saida_ao_excluir_usuario(self):
        # FK usuario_autorizou -> usuarios ON DELETE SET NULL: excluir o usuário
        # preserva a saída e anula a referência ao autor (sem órfão apontando para id
        # inexistente), sem travar o deletar_usuario.
        admin_u = self.mk_admin()
        sid = self.mk_student()
        with self.get_db() as c:
            uid = c.execute("SELECT id FROM usuarios WHERE username=%s", (admin_u,)).fetchone()['id']
            c.execute("""INSERT INTO saidas
                (aluno,data_saida,horario,motivo,responsavel_escola,tipo_saida,status,usuario_autorizou)
                VALUES (%s,'2099-02-02','12:00','x','y','sozinho','concluida',%s)""", (sid, uid))
        with self.get_db() as c:
            c.execute("DELETE FROM usuarios WHERE id=%s", (uid,))
        with self.get_db() as c:
            row = c.execute("SELECT usuario_autorizou FROM saidas WHERE aluno=%s", (sid,)).fetchone()
        self.assertIsNotNone(row)                       # saída preservada
        self.assertIsNone(row['usuario_autorizou'])     # referência ao autor anulada

    # ----- F-04: transporte (CA) e separação migrator/runtime -----
    def test_f04_sslrootcert_incluido_quando_configurado(self):
        import app.core.database as db
        prev = os.environ.get('DATABASE_SSLROOTCERT')
        try:
            os.environ['DATABASE_SSLROOTCERT'] = '/etc/ssl/certs/ca.pem'
            self.assertEqual(db._conn_kwargs().get('sslrootcert'), '/etc/ssl/certs/ca.pem')
            os.environ.pop('DATABASE_SSLROOTCERT', None)
            self.assertNotIn('sslrootcert', db._conn_kwargs())   # sem CA, não força
        finally:
            if prev is None:
                os.environ.pop('DATABASE_SSLROOTCERT', None)
            else:
                os.environ['DATABASE_SSLROOTCERT'] = prev

    def test_f04_migracao_usa_url_separada_quando_definida(self):
        import app.core.database as db
        prev = os.environ.get('MIGRATION_DATABASE_URL')
        try:
            os.environ['MIGRATION_DATABASE_URL'] = 'postgresql://migrador@127.0.0.1:55432/outro_db'
            self.assertEqual(db._migration_conn_kwargs()['dbname'], 'outro_db')
            self.assertEqual(db._migration_conn_kwargs()['user'], 'migrador')
            os.environ.pop('MIGRATION_DATABASE_URL', None)
            # Sem MIGRATION_DATABASE_URL, cai no DATABASE_URL (mesmo banco do runtime).
            self.assertEqual(db._migration_conn_kwargs()['dbname'], 'secureedu_test')
        finally:
            if prev is None:
                os.environ.pop('MIGRATION_DATABASE_URL', None)
            else:
                os.environ['MIGRATION_DATABASE_URL'] = prev

    def test_f04_boot_pula_ddl_quando_desligado(self):
        import app.core.database as db
        import app.core.migrations as mig
        from unittest.mock import patch
        from app import create_app
        prev = os.environ.get('RUN_DB_MIGRATIONS')
        try:
            with patch.object(db, 'migrate_database') as m_mig, \
                    patch.object(mig, 'run_migrations') as m_run:
                os.environ['RUN_DB_MIGRATIONS'] = 'false'
                create_app()                      # runtime sem privilégio de DDL
                m_mig.assert_not_called()
                m_run.assert_not_called()
                os.environ['RUN_DB_MIGRATIONS'] = 'true'
                create_app()                      # padrão: roda no boot
                self.assertTrue(m_mig.called and m_run.called)
        finally:
            if prev is None:
                os.environ.pop('RUN_DB_MIGRATIONS', None)
            else:
                os.environ['RUN_DB_MIGRATIONS'] = prev


if __name__ == '__main__':
    unittest.main()
