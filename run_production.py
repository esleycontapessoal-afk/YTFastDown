import os

from waitress import serve

from app import app


if __name__ == '__main__':
    host = os.getenv('HOST', '0.0.0.0').strip() or '0.0.0.0'
    port = int(os.getenv('PORT', '3000'))
    serve(app, host=host, port=port)
