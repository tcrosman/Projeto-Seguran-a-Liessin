"""Executa o DDL/migrações do banco com o papel de MIGRAÇÃO (F-04).

Uso (passo de deploy, antes de subir a aplicação):

    MIGRATION_DATABASE_URL=postgresql://migrador:...@host/secureedu \
        python -m app.core.migrate

Separa o papel que cria/altera tabelas (precisa de DDL) do papel de runtime, que
pode rodar com privilégio mínimo quando RUN_DB_MIGRATIONS=false. Se
MIGRATION_DATABASE_URL não estiver definida, usa DATABASE_URL.
"""

from app.core.database import migrate_database
from app.core.migrations import run_migrations


def main():
    migrate_database()
    run_migrations()
    print('Migrações aplicadas com sucesso.')


if __name__ == '__main__':
    main()
