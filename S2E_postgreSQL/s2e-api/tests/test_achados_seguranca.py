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
                reset_tokens, reset_tokens_pais, auth_attempts, logs_alunos,
                responsaveis, usuarios, alunos RESTART IDENTITY CASCADE""")
        self.hash = generate_password_hash(STRONG, method='pbkdf2:sha256')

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
        from app.core.clock import school_now  # noqa
        cl = self.app.test_client()
        tok = re.search(r'name="csrf_token" value="([^"]+)"', cl.get('/').get_data(as_text=True)).group(1)
        cl.post('/', data={'csrf_token': tok, 'u': username, 's': STRONG})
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


if __name__ == '__main__':
    unittest.main()
