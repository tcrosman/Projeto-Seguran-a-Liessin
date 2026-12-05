import os
import sys

# Aponta para s2e-api/ onde o módulo 'app' está
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 's2e-api'))

from app import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.getenv('PORT', 8004))
    debug = (os.getenv('APP_ENV', 'production').lower() == 'development'
             and os.getenv('FLASK_DEBUG', 'false').lower() == 'true')
    # N17: o servidor embutido do Werkzeug nunca deve ser exposto em todas as
    # interfaces de rede. Em produção use um servidor WSGI (ex.: waitress ou
    # gunicorn servindo 'run:app') atrás de um proxy reverso; este bloco é só
    # para execução local, então fica sempre no host de loopback.
    app.run(host='127.0.0.1', port=port, debug=debug)
