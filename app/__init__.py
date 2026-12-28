from flask import Flask
from database import init_db
import os
import sys

try:
    from werkzeug.middleware.proxy_fix import ProxyFix
except ImportError:
    ProxyFix = None

print("🔥🔥🔥 INIT REAL EJECUTADO 🔥🔥🔥")

# Asegura que la raíz del proyecto esté en sys.path al importar desde app/__init__.py
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


def create_app():
    app = Flask(__name__)

    print("🔥 APP IMPORTADA DESDE:", __file__)

    # 🔐 CLAVE SEGURA (usa variable de entorno en producción)
    app.secret_key = os.getenv("SECRET_KEY", "dev_super_secret_key")

    # 🔥 CONFIG COOKIES (PRODUCCIÓN)
    app.config["SESSION_COOKIE_SECURE"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    # 🔥 IMPORTANTE (evita errores con proxies como Render / Railway)
    app.config["PREFERRED_URL_SCHEME"] = "https"
    if ProxyFix is not None:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    # 🔥 Inicializar DB (tablas + columnas/índices multinegocio + pool Twilio + citas)
    with app.app_context():
        try:
            init_db()
            print("✅ Base de datos inicializada correctamente (incluye soporte multinegocio + pool Twilio + citas)")
        except Exception as e:
            print("❌ ERROR init_db:", e)

    # 🔥 BLUEPRINT PRINCIPAL EXISTENTE
    from .routes import main
    app.register_blueprint(main)

    # 🔥 BLUEPRINT MULTI-NICHO desde automatizacion_multi.py en la raíz
    try:
        from automatizacion_multi import multi_bp, inicializar_esquema_multi
        with app.app_context():
            try:
                inicializar_esquema_multi()
                print("✅ Esquema multi-nicho verificado correctamente")
            except Exception as e:
                print("⚠️ Aviso esquema multi-nicho:", e)
        app.register_blueprint(multi_bp)
    except Exception as e:
        print("❌ Error cargando automatizacion_multi:", e)

    # 🔥 EXTENSIÓN ADITIVA (nichos, conjuntos/trasteos, cuotas SMS, descansos, walk-in, sesiones)
    try:
        from extension_nichos_y_cuotas import inicializar_extension_segura
        with app.app_context():
            try:
                inicializar_extension_segura()
                print("✅ Extensión de nichos y cuotas verificada correctamente")
            except Exception as e:
                print("⚠️ Aviso extensión nichos/cuotas:", e)
    except Exception as e:
        print("⚠️ Extensión nichos/cuotas no cargada:", e)

    # 🔥 BLUEPRINT EQUIPO CRM (alta de profesionales, descansos y resumen diario)
    try:
        from equipo_crm_routes import equipo_bp
        app.register_blueprint(equipo_bp)
        print("✅ Blueprint de equipo CRM registrado")
    except Exception as e:
        print("⚠️ Aviso equipo_crm_routes:", e)

    print("🔥 RUTAS REGISTRADAS:")
    print(app.url_map)

    return app
