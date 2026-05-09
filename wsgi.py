"""WSGI entrypoint for PythonAnywhere (or any WSGI host).

PythonAnywhere generates a WSGI file at
  /var/www/<user>_pythonanywhere_com_wsgi.py

Replace its contents with:
    import sys, os
    sys.path.insert(0, '/home/<user>/recipe')
    os.environ.setdefault('GEMINI_API_KEY', '...')   # or use a .env loader
    os.environ.setdefault('DB_PATH', '/home/<user>/recipe/data/recipes.db')
    from wsgi import application

This file simply re-exports the Flask app as ``application``, which is the
WSGI standard.
"""
from app import app as application

if __name__ == "__main__":
    application.run()
