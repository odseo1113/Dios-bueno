from flask import Flask
from database import init_db
import os

try:
    from werkzeug.middleware.proxy_fix import ProxyFix
except ImportError:
    ProxyFix = None

print("🔥🔥🔥 INIT REAL EJECUTADO 🔥🔥🔥")

def create_app():
    app = Flask(__name__)

    print("🔥 APP IMPORTADA DESDE:", __file__)

    app.secret_key = os.getenv("SECRET_KEY", "dev_super_secret_key")

    app.config["SESSION_COOKIE_SECURE"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    app.config["PREFERRED_URL_SCHEME"] = "https"
    if ProxyFix is not None:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    with app.app_context():
        try:
            init_db()
            print("✅ Base de datos inicializada correctamente (incluye soporte multinegocio + pool Twilio + citas)")
        except Exception as e:
            print("❌ ERROR init_db:", e)

    from .routes import main
    app.register_blueprint(main)

    # 🔥 BLUEPRINT MULTI-NICHO desde el módulo ya existente en app/
    from .automatizacion_multi import multi_bp, inicializar_esquema_multi
    with app.app_context():
        try:
            inicializar_esquema_multi()
            print("✅ Esquema multi-nicho verificado correctamente")
        except Exception as e:
            print("⚠️ Aviso esquema multi-nicho:", e)
    app.register_blueprint(multi_bp)

    print("🔥 RUTAS REGISTRADAS:")
    print(app.url_map)

    return app
