import psycopg2
import psycopg2.extras
import psycopg2.pool
import os
import threading
from contextlib import contextmanager
from urllib.parse import urlparse, unquote
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(__file__).resolve().parents[2] / '.env')


def _conn_kwargs(url=None):
    url = url if url is not None else os.getenv('DATABASE_URL', '')
    if not url:
        raise RuntimeError("DATABASE_URL não configurada no .env")
    p = urlparse(url)
    sslmode = os.getenv('DATABASE_SSLMODE', 'require')
    if sslmode not in {'require', 'verify-ca', 'verify-full'} and not (
        os.getenv('APP_ENV', 'production').lower() == 'test'
        and p.hostname in {'localhost', '127.0.0.1', '::1'}
    ):
        raise RuntimeError('DATABASE_SSLMODE alternativo permitido somente em teste local')
    kwargs = dict(
        host=p.hostname,
        port=p.port or 5432,
        dbname=unquote(p.path.lstrip('/')),
        user=unquote(p.username) if p.username else None,
        password=unquote(p.password) if p.password else None,
        sslmode=sslmode,
    )
    # F-04: com verify-ca/verify-full, o psycopg2 precisa da CA para validar a
    # identidade do servidor. Sem DATABASE_SSLROOTCERT, `require` apenas cifra.
    sslrootcert = os.getenv('DATABASE_SSLROOTCERT', '').strip()
    if sslrootcert:
        kwargs['sslrootcert'] = sslrootcert
    return kwargs


def _migration_conn_kwargs():
    """F-04: conexão das migrações (DDL). Usa MIGRATION_DATABASE_URL quando definida
    — um papel com privilégio de DDL, separado do papel de runtime (privilégio
    mínimo). Sem ela, cai no DATABASE_URL."""
    return _conn_kwargs(os.getenv('MIGRATION_DATABASE_URL') or os.getenv('DATABASE_URL', ''))


def _get_connection():
    return psycopg2.connect(**_conn_kwargs())


@contextmanager
def get_migration_db():
    """Conexão dedicada e fora do pool para DDL/migrações, possivelmente com um
    papel diferente do runtime (ver _migration_conn_kwargs)."""
    raw = psycopg2.connect(**_migration_conn_kwargs())
    conn = _PgConn(raw)
    try:
        yield conn
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()


# N13: pool de conexões. Antes, cada consulta abria (e fechava) uma conexão nova
# — um handshake TCP/TLS por requisição. O pool reaproveita conexões.
_pool = None
_pool_pid = None
_pool_slots = None
_pool_lock = threading.Lock()


def _pool_size():
    """Máximo de conexões no pool. DB_POOL_SIZE=0 desliga o pool (volta a abrir
    uma conexão por chamada). Valor inválido cai no padrão."""
    try:
        return int(os.getenv('DB_POOL_SIZE', '5'))
    except ValueError:
        return 5


def _pool_timeout():
    """Tempo máximo para aguardar uma conexão disponível no pool."""
    try:
        value = float(os.getenv('DB_POOL_TIMEOUT_SECONDS', '5'))
    except ValueError:
        return 5.0
    return max(0.1, value)


def _get_pool():
    """Pool por processo, criado sob demanda. É recriado quando o PID muda: o
    gunicorn faz fork dos workers e conexões de banco não podem ser herdadas
    entre processos (o pool herdado é abandonado, nunca fechado aqui, pois seus
    sockets pertencem ao processo pai)."""
    global _pool, _pool_pid, _pool_slots
    if _pool_size() <= 0:
        return None
    pid = os.getpid()
    if _pool is not None and _pool_pid == pid:
        return _pool
    with _pool_lock:
        if _pool is not None and _pool_pid == pid:
            return _pool
        size = _pool_size()
        _pool = psycopg2.pool.ThreadedConnectionPool(1, size, **_conn_kwargs())
        _pool_slots = threading.BoundedSemaphore(size)
        _pool_pid = pid
        return _pool


def _reset_pool_for_tests():
    """Fecha e esquece o pool atual. Usado só em teste, ao alternar DB_POOL_SIZE;
    nunca é chamado em produção."""
    global _pool, _pool_pid, _pool_slots
    with _pool_lock:
        if _pool is not None:
            try:
                _pool.closeall()
            except Exception:
                pass
        _pool = None
        _pool_pid = None
        _pool_slots = None


class _PgConn:
    """Wrap psycopg2 para manter a mesma interface conn.execute() do sqlite3."""

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql, params=None):
        cur = self._raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(sql, params or ())
        return cur

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()


@contextmanager
def get_db():
    """Context manager para conexão com banco de dados PostgreSQL.

    N13: pega uma conexão do pool do processo e a devolve ao fim do bloco. Se o
    pool estiver esgotado, aguarda por DB_POOL_TIMEOUT_SECONDS e falha de forma
    controlada. Nunca abre conexões extras além de DB_POOL_SIZE.
    Uma conexão que quebrou (fechada ou com rollback falho) é descartada, nunca
    reciclada.
    """
    pool = _get_pool()
    raw = None
    from_pool = False
    slot_acquired = False
    if pool is not None:
        slots = _pool_slots
        slot_acquired = slots.acquire(timeout=_pool_timeout())
        if not slot_acquired:
            raise psycopg2.OperationalError('Tempo esgotado aguardando conexão do banco')
        try:
            raw = pool.getconn()
            if raw.closed:                 # conexão morta no pool: descarta
                pool.putconn(raw, close=True)
                raw = pool.getconn()
        except Exception:
            slots.release()
            slot_acquired = False
            raise
        else:
            from_pool = raw is not None
    if raw is None:
        if slot_acquired:
            _pool_slots.release()
            slot_acquired = False
        raw = _get_connection()
        from_pool = False

    conn = _PgConn(raw)
    broken = False
    try:
        yield conn
        raw.commit()
    except Exception:
        try:
            raw.rollback()
        except Exception:
            broken = True                  # conexão inutilizável
        raise
    finally:
        if from_pool:
            try:
                pool.putconn(raw, close=bool(broken or raw.closed))
            finally:
                if slot_acquired:
                    _pool_slots.release()
        else:
            raw.close()


def _col_exists(conn, table, column):
    row = conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name=%s AND column_name=%s",
        (table, column)
    ).fetchone()
    return row is not None


def _add_constraint(conn, table, name, definition):
    """F-01: adiciona uma constraint (FK/CHECK) de forma idempotente e segura.

    Usa NOT VALID: a constraint passa a valer para toda escrita NOVA imediatamente,
    mas o PostgreSQL NÃO varre nem rejeita linhas legadas — então a migração nunca
    trava a inicialização por causa de dados antigos. Depois do saneamento, a escola
    pode promover com `ALTER TABLE ... VALIDATE CONSTRAINT <name>`. `table`, `name` e
    `definition` são literais do código (nunca entrada de usuário)."""
    exists = conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = %s", (name,)
    ).fetchone()
    if not exists:
        conn.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} {definition} NOT VALID")


def init_db(app):
    """Inicializa o banco de dados e aplica migrações"""
    with app.app_context():
        migrate_database()


def migrate_database():
    """Migrações automáticas — verifica information_schema antes de ALTER TABLE.

    F-04: roda numa conexão de migração dedicada (get_migration_db), para que o DDL
    possa usar um papel com privilégio separado do runtime."""
    with get_migration_db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(746392019)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS alunos (
                id SERIAL PRIMARY KEY, nome TEXT NOT NULL, turma TEXT NOT NULL,
                serie TEXT NOT NULL, saida_seg TEXT, saida_ter TEXT,
                saida_qua TEXT, saida_qui TEXT, saida_sex TEXT,
                responsaveis TEXT, foto_path TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS usuarios (
                id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'basico',
                email TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS saidas (
                id SERIAL PRIMARY KEY, aluno INTEGER NOT NULL,
                data_saida TEXT NOT NULL, horario TEXT NOT NULL,
                motivo TEXT NOT NULL, status TEXT NOT NULL,
                responsavel_escola TEXT, tipo_saida TEXT, acompanhante TEXT,
                documento_path TEXT
            )
        """)
        if not _col_exists(conn, 'usuarios', 'auth_version'):
            conn.execute("ALTER TABLE usuarios ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 0")
        # Colunas extras na tabela alunos
        for col in ['telefone', 'email_responsavel', 'data_nascimento', 'alergias', 'observacoes']:
            if not _col_exists(conn, 'alunos', col):
                conn.execute(f"ALTER TABLE alunos ADD COLUMN {col} TEXT")
        if not _col_exists(conn, 'alunos', 'school_external_id'):
            conn.execute('ALTER TABLE alunos ADD COLUMN school_external_id TEXT')
        if not _col_exists(conn, 'alunos', 'is_demo'):
            conn.execute('ALTER TABLE alunos ADD COLUMN is_demo BOOLEAN NOT NULL DEFAULT FALSE')
        conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS uq_alunos_school_external_id ON alunos(school_external_id)')

        # Coluna usuario_autorizou na tabela saidas
        if not _col_exists(conn, 'saidas', 'usuario_autorizou'):
            conn.execute("ALTER TABLE saidas ADD COLUMN usuario_autorizou INTEGER")

        # Tabela de logs de alunos (auditoria)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS logs_alunos (
                id SERIAL PRIMARY KEY,
                aluno_id INTEGER NOT NULL,
                usuario_id INTEGER NOT NULL,
                acao TEXT NOT NULL,
                dados_antigos TEXT,
                dados_novos TEXT,
                data_hora TEXT NOT NULL
            )
        """)

        # Tabela de consentimentos LGPD
        conn.execute("""
            CREATE TABLE IF NOT EXISTS consentimentos (
                id SERIAL PRIMARY KEY,
                aluno_id INTEGER NOT NULL,
                aceitou BOOLEAN NOT NULL,
                ip TEXT NOT NULL,
                data_hora TEXT NOT NULL
            )
        """)

        # Portal dos responsáveis: contas (só email + nome ficam localmente — LGPD)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS responsaveis (
                id          SERIAL PRIMARY KEY,
                email       TEXT UNIQUE NOT NULL,
                nome        TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                status      TEXT NOT NULL DEFAULT 'pendente',
                criado_em   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        if not _col_exists(conn, 'responsaveis', 'auth_version'):
            conn.execute("ALTER TABLE responsaveis ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 0")
        if not _col_exists(conn, 'responsaveis', 'school_external_id'):
            conn.execute('ALTER TABLE responsaveis ADD COLUMN school_external_id TEXT')
        if not _col_exists(conn, 'responsaveis', 'is_demo'):
            conn.execute('ALTER TABLE responsaveis ADD COLUMN is_demo BOOLEAN NOT NULL DEFAULT FALSE')

        # Tokens de 2FA enviados por email (6 dígitos, expiram em 10 min)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tokens_2fa (
                id             SERIAL PRIMARY KEY,
                responsavel_id INTEGER NOT NULL,
                token          TEXT NOT NULL,
                expires_at     TIMESTAMP NOT NULL,
                usado          BOOLEAN DEFAULT FALSE,
                criado_em      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # N4: 2FA por e-mail para a equipe com perfil elevado (admin/básico).
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tokens_2fa_equipe (
                id             SERIAL PRIMARY KEY,
                usuario_id     INTEGER NOT NULL,
                token          TEXT NOT NULL,
                expires_at     TIMESTAMP NOT NULL,
                usado          BOOLEAN DEFAULT FALSE,
                criado_em      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Solicitações de saída criadas pelos responsáveis (revisadas pelo admin antes de virar saida)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS solicitacoes_saida (
                id                 SERIAL PRIMARY KEY,
                responsavel_id     INTEGER NOT NULL,
                aluno_id           INTEGER NOT NULL,
                data_solicitada    TEXT NOT NULL,
                horario_solicitado TEXT,
                motivo             TEXT,
                status             TEXT NOT NULL DEFAULT 'aguardando',
                revisado_por       INTEGER,
                revisado_em        TIMESTAMP,
                criado_em          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Colunas adicionadas após criação inicial da tabela solicitacoes_saida
        for col in ['tipo_saida', 'acompanhante', 'responsavel_escola']:
            if not _col_exists(conn, 'solicitacoes_saida', col):
                conn.execute(f"ALTER TABLE solicitacoes_saida ADD COLUMN {col} TEXT")

        # Associação explícita para novas aprovações. Registros anteriores ficam
        # nulos até uma conciliação supervisionada, sem associação presumida.
        if not _col_exists(conn, 'saidas', 'solicitacao_id'):
            conn.execute("ALTER TABLE saidas ADD COLUMN solicitacao_id INTEGER REFERENCES solicitacoes_saida(id)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_saidas_solicitacao ON saidas(solicitacao_id) WHERE solicitacao_id IS NOT NULL")

        # Vínculos confirmados pela consulta escolar; dados legados ficam para conciliação.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vinculos_pais_alunos (
                id             SERIAL PRIMARY KEY,
                responsavel_id INTEGER NOT NULL,
                aluno_id       INTEGER NOT NULL,
                criado_em      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(responsavel_id, aluno_id)
            )
        """)

        # Tokens de redefinição de senha para responsáveis
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reset_tokens_pais (
                id             SERIAL PRIMARY KEY,
                responsavel_id INTEGER NOT NULL,
                token          TEXT NOT NULL UNIQUE,
                expires_at     TIMESTAMP NOT NULL,
                criado_em      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS auth_attempts (
                key TEXT PRIMARY KEY,
                failures INTEGER NOT NULL,
                window_start TIMESTAMP NOT NULL,
                blocked_until TIMESTAMP
            )
        """)

        # N8: trilha de auditoria de ações administrativas. Em produção o usuário
        # da aplicação deve ter apenas INSERT/SELECT aqui (sem UPDATE/DELETE).
        conn.execute("""
            CREATE TABLE IF NOT EXISTS auditoria (
                id         SERIAL PRIMARY KEY,
                criado_em  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                usuario    TEXT,
                acao       TEXT NOT NULL,
                detalhe    TEXT,
                ip         TEXT
            )
        """)

        # N16: unicidade sem distinguir maiúsculas/minúsculas. Só cria o índice se não
        # houver colisão prévia, para não travar a inicialização; dados devem ser saneados antes.
        if conn.execute("SELECT COUNT(*) AS n FROM (SELECT 1 FROM usuarios "
                        "GROUP BY lower(username) HAVING COUNT(*) > 1) d").fetchone()['n'] == 0:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_usuarios_username_lower "
                         "ON usuarios (lower(username))")
        if conn.execute("SELECT COUNT(*) AS n FROM (SELECT 1 FROM usuarios "
                        "WHERE email IS NOT NULL AND email <> '' "
                        "GROUP BY lower(email) HAVING COUNT(*) > 1) d").fetchone()['n'] == 0:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_usuarios_email_lower "
                         "ON usuarios (lower(email)) WHERE email IS NOT NULL AND email <> ''")
        if conn.execute("SELECT COUNT(*) AS n FROM (SELECT 1 FROM responsaveis "
                        "GROUP BY lower(email) HAVING COUNT(*) > 1) d").fetchone()['n'] == 0:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_responsaveis_email_lower "
                         "ON responsaveis (lower(email))")

        # ---- F-01: invariantes estruturais no banco (defesa em profundidade) ----
        # O app já garante estes invariantes por lógica/locks; aqui o próprio banco
        # passa a recusá-los. Entram como NOT VALID (ver _add_constraint): valem para
        # toda escrita nova sem varrer/rejeitar linhas legadas (não travam o boot).

        # Estados e papéis válidos (colunas enum-like em TEXT).
        _add_constraint(conn, 'usuarios', 'ck_usuarios_role',
                        "CHECK (role IN ('admin','basico','vigia'))")
        _add_constraint(conn, 'saidas', 'ck_saidas_status',
                        "CHECK (status IN ('pendente','concluida','nao_realizada'))")
        _add_constraint(conn, 'saidas', 'ck_saidas_tipo',
                        "CHECK (tipo_saida IS NULL OR tipo_saida IN ('sozinho','acompanhado'))")
        _add_constraint(conn, 'solicitacoes_saida', 'ck_sol_status',
                        "CHECK (status IN ('aguardando','aprovado','rejeitado','cancelado','expirada'))")
        _add_constraint(conn, 'solicitacoes_saida', 'ck_sol_tipo',
                        "CHECK (tipo_saida IS NULL OR tipo_saida IN ('sozinho','acompanhado'))")

        # FKs → alunos com ON DELETE CASCADE: elimina órfãos e mantém o fluxo de
        # exclusão de aluno funcionando (ao excluir, leva junto saídas/solicitações/
        # vínculos/logs daquele aluno, em vez de deixá-los pendurados).
        _add_constraint(conn, 'saidas', 'fk_saidas_aluno',
                        "FOREIGN KEY (aluno) REFERENCES alunos(id) ON DELETE CASCADE")
        _add_constraint(conn, 'solicitacoes_saida', 'fk_sol_aluno',
                        "FOREIGN KEY (aluno_id) REFERENCES alunos(id) ON DELETE CASCADE")
        _add_constraint(conn, 'vinculos_pais_alunos', 'fk_vinc_aluno',
                        "FOREIGN KEY (aluno_id) REFERENCES alunos(id) ON DELETE CASCADE")
        _add_constraint(conn, 'logs_alunos', 'fk_logs_aluno',
                        "FOREIGN KEY (aluno_id) REFERENCES alunos(id) ON DELETE CASCADE")

        # FKs → responsaveis (RESTRICT padrão): nada exclui responsáveis (o bloqueio
        # só muda status), então isto apenas impede vínculo/solicitação órfãos.
        _add_constraint(conn, 'solicitacoes_saida', 'fk_sol_responsavel',
                        "FOREIGN KEY (responsavel_id) REFERENCES responsaveis(id)")
        _add_constraint(conn, 'vinculos_pais_alunos', 'fk_vinc_responsavel',
                        "FOREIGN KEY (responsavel_id) REFERENCES responsaveis(id)")

        # FKs → usuarios com ON DELETE SET NULL: colunas que apenas registram "quem
        # autorizou/revisou" (ambas nulas-aceitas). Ao excluir um usuário, a saída/
        # solicitação é preservada e a referência ao autor vira NULL — sem órfão
        # apontando para um id inexistente e sem travar o deletar_usuario.
        # (logs_alunos.usuario_id é NOT NULL e fica de fora até decidir se o registro
        # de auditoria deve aceitar autor nulo.)
        _add_constraint(conn, 'saidas', 'fk_saidas_autorizou',
                        "FOREIGN KEY (usuario_autorizou) REFERENCES usuarios(id) ON DELETE SET NULL")
        _add_constraint(conn, 'solicitacoes_saida', 'fk_sol_revisor',
                        "FOREIGN KEY (revisado_por) REFERENCES usuarios(id) ON DELETE SET NULL")

        # No máximo UMA saída 'pendente' por aluno/data. O app já serializa por
        # advisory lock; o índice é a garantia estrutural. Guardado para não travar
        # caso haja duplicidade legada (que deve ser saneada antes de valer).
        if conn.execute("SELECT COUNT(*) AS n FROM (SELECT 1 FROM saidas "
                        "WHERE status='pendente' GROUP BY aluno, data_saida "
                        "HAVING COUNT(*) > 1) d").fetchone()['n'] == 0:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_saidas_pendente_aluno_data "
                         "ON saidas (aluno, data_saida) WHERE status='pendente'")


def expirar_saidas_nao_liberadas(conn):
    """Marca como 'nao_realizada' as saídas aprovadas cuja data já passou sem terem sido liberadas pela segurança."""
    conn.execute("""
        UPDATE saidas SET status = 'nao_realizada'
        WHERE status = 'pendente'
          AND data_saida < TO_CHAR((CURRENT_TIMESTAMP AT TIME ZONE 'America/Sao_Paulo')::date, 'YYYY-MM-DD')
    """)


def expirar_solicitacoes_pendentes(conn):
    """N10: marca como 'expirada' as solicitações ainda 'aguardando' cuja data já passou,
    para a fila de aprovação não acumular pedidos que não podem mais ser atendidos."""
    conn.execute("""
        UPDATE solicitacoes_saida SET status = 'expirada'
        WHERE status = 'aguardando'
          AND data_solicitada < TO_CHAR((CURRENT_TIMESTAMP AT TIME ZONE 'America/Sao_Paulo')::date, 'YYYY-MM-DD')
    """)
