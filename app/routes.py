from flask import Blueprint, request, session, redirect
from twilio.twiml.messaging_response import MessagingResponse
from database import (
    guardar_usuario,
    registrar_cliente,
    obtener_respuesta,
    guardar_respuesta,
    normalizar_numero,
    obtener_respuestas,
    eliminar_respuesta,
    validar_usuario,
    crear_cuenta,
    conectar,
    eliminar_cliente,
    guardar_estado,
    obtener_estado,
    obtener_negocio_por_numero_destino,
    guardar_cita,
    obtener_negocio_por_cliente,
)

import os

SETUP_SECRET = os.getenv("SETUP_SECRET", "dev_secret_123")
NUMERO_NEGOCIO_DEFAULT = normalizar_numero("3229252177") or "3229252177"

print("🚀 VERSION FINAL PRODUCCION")
print("🔥 BOT VENTAS + CITAS ACTIVADO")

main = Blueprint("main", __name__)


def _resolver_business_id_desde_tipo(tipo_valor):
    if not tipo_valor:
        return None
    negocio_info = obtener_negocio_por_numero_destino(tipo_valor)
    if negocio_info and negocio_info.get("business_id") is not None:
        return negocio_info["business_id"]
    return None


def _buscar_respuesta_con_respaldo(negocio, clave, business_id=None):
    candidatos_negocio = []
    for cand in [negocio, normalizar_numero(negocio) if negocio else None, NUMERO_NEGOCIO_DEFAULT]:
        if cand and cand not in candidatos_negocio:
            candidatos_negocio.append(cand)

    for cand in candidatos_negocio:
        resp_texto = obtener_respuesta(cand, clave, business_id=business_id)
        if resp_texto:
            return resp_texto

    if business_id is not None:
        for cand in candidatos_negocio:
            resp_texto = obtener_respuesta(cand, clave, business_id=None)
            if resp_texto:
                return resp_texto

    return None


# =========================
# 🔹 BASICO
# =========================

@main.route("/")
def home():
    return "BOT OK 🚀"


@main.route("/ping")
def ping():
    return "pong"


# =========================
# 🔥 REGISTRO
# =========================
@main.route("/registro")
def registro_form():

    return """
    <h2>📝 Registro</h2>

    <form action="/registro" method="post">

        Usuario:<br>
        <input name="username"><br><br>

        Contraseña:<br>
        <input name="password" type="password"><br><br>

        Número WhatsApp:<br>
        <input name="numero"><br><br>

        <button type="submit">
            Registrarse
        </button>

    </form>
    """


@main.route("/registro", methods=["POST"])
def registro():

    from database import obtener_numero_disponible

    username = request.form.get("username")
    password = request.form.get("password")
    numero_cliente = request.form.get("numero")

    if not username or not password or not numero_cliente:
        return "❌ Faltan datos"

    numero_cliente = normalizar_numero(numero_cliente)

    numero_twilio = obtener_numero_disponible()

    if not numero_twilio:
        return "❌ No hay números disponibles"

    business_id = _resolver_business_id_desde_tipo(numero_twilio)

    crear_cuenta(
        username,
        password,
        numero_twilio,
        numero_cliente,
        business_id=business_id
    )

    # =========================
    # 🔥 RESPUESTAS DEFAULT
    # =========================

    guardar_respuesta(
        numero_twilio,
        "hola",
        f"👋 Hola, somos {username} 🤖\n\n"
        "🔥 Tenemos disponibilidad HOY\n\n"
        "1️⃣ Servicios\n"
        "2️⃣ Precios\n"
        "3️⃣ Agendar cita\n"
        "4️⃣ Ubicación\n\n"
        "Responde con el número 👇",
        business_id=business_id
    )

    guardar_respuesta(
        numero_twilio,
        "1",
        "📋 Nuestros servicios disponibles",
        business_id=business_id
    )

    guardar_respuesta(
        numero_twilio,
        "2",
        "💰 Consulta nuestros precios",
        business_id=business_id
    )

    guardar_respuesta(
        numero_twilio,
        "4",
        "📍 Estamos disponibles hoy",
        business_id=business_id
    )

    return f"""
    <h2>✅ BOT ACTIVADO</h2>

    <b>Tu número asignado:</b><br><br>

    +{numero_twilio}<br><br>

    <a href="/login">
        Ir al panel
    </a>
    """


# =========================
# 🔐 LOGIN
# =========================
@main.route("/login", methods=["GET"])
def login_form():

    return """
    <h2>🔐 Login</h2>

    <form action="/login" method="POST">

        Usuario:<br>
        <input name="username"><br><br>

        Password:<br>
        <input name="password" type="password"><br><br>

        <button type="submit">
            Entrar
        </button>

    </form>
    """


@main.route("/login", methods=["POST"])
def login():

    username = request.form.get("username")
    password = request.form.get("password")

    tipo = validar_usuario(username, password)

    if tipo:
        session["tipo"] = tipo
        business_id = _resolver_business_id_desde_tipo(tipo)
        if business_id is not None:
            session["business_id"] = business_id
        else:
            session.pop("business_id", None)
        return redirect("/panel")

    return "❌ Credenciales incorrectas"


@main.route("/logout")
def logout():

    session.clear()

    return redirect("/login")


# =========================
# 🔥 PANEL PROFESIONAL
# =========================
@main.route("/panel")
def panel():

    if "tipo" not in session:
        return redirect("/login")

    tipo = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(tipo)

    conn = conectar()
    cursor = conn.cursor()

    # =========================
    # 🔥 MENSAJES
    # =========================
    try:
        if business_id is not None:
            cursor.execute("""
                SELECT COUNT(*)
                FROM usuarios
                WHERE business_id = %s OR tipo = %s
            """, (business_id, tipo))
        else:
            cursor.execute("""
                SELECT COUNT(*)
                FROM usuarios
                WHERE tipo = %s
            """, (tipo,))

        total_mensajes = cursor.fetchone()[0]

    except Exception:
        total_mensajes = 0

    # =========================
    # 🔥 CLIENTES
    # =========================
    try:
        if business_id is not None:
            cursor.execute("""
                SELECT COUNT(*)
                FROM clientes
                WHERE business_id = %s OR tipo = %s
            """, (business_id, tipo))
        else:
            cursor.execute("""
                SELECT COUNT(*)
                FROM clientes
                WHERE tipo = %s
            """, (tipo,))

        total_clientes = cursor.fetchone()[0]

    except Exception:
        total_clientes = 0

    # =========================
    # 🔥 CITAS
    # =========================
    try:
        if business_id is not None:
            cursor.execute("""
                SELECT COUNT(*)
                FROM citas
                WHERE business_id = %s OR negocio = %s
            """, (business_id, tipo))
        else:
            cursor.execute("""
                SELECT COUNT(*)
                FROM citas
                WHERE negocio = %s
            """, (tipo,))

        total_citas = cursor.fetchone()[0]

    except Exception:
        total_citas = 0

    conn.close()

    return f"""
    <html>

    <head>

        <title>Panel SaaS</title>

        <style>

            body {{
                background: #f5f7fb;
                font-family: Arial;
                padding: 30px;
            }}

            .card-container {{
                display: flex;
                gap: 20px;
                flex-wrap: wrap;
                margin-bottom: 30px;
            }}

            .card {{
                background: white;
                padding: 25px;
                border-radius: 15px;
                box-shadow: 0 2px 10px rgba(0,0,0,0.08);
                min-width: 220px;
            }}

            .number {{
                font-size: 35px;
                font-weight: bold;
                margin-top: 10px;
            }}

            .menu {{
                background: white;
                padding: 25px;
                border-radius: 15px;
                box-shadow: 0 2px 10px rgba(0,0,0,0.08);
            }}

            .menu a {{
                display: block;
                padding: 15px;
                margin-bottom: 10px;
                background: #0d6efd;
                color: white;
                text-decoration: none;
                border-radius: 10px;
                font-weight: bold;
            }}

            .logout {{
                background: #dc3545 !important;
            }}

        </style>

    </head>

    <body>

        <h1>🤖 Panel SaaS WhatsApp</h1>

        <p>
            <b>Negocio:</b> {tipo}
        </p>

        <div class="card-container">

            <div class="card">
                <h3>💬 Mensajes</h3>
                <div class="number">
                    {total_mensajes}
                </div>
            </div>

            <div class="card">
                <h3>👥 Clientes</h3>
                <div class="number">
                    {total_clientes}
                </div>
            </div>

            <div class="card">
                <h3>📅 Citas</h3>
                <div class="number">
                    {total_citas}
                </div>
            </div>

        </div>

        <div class="menu">

            <a href="/clientes">
                👥 Ver clientes
            </a>

            <a href="/respuestas">
                📋 Ver respuestas
            </a>

            <a href="/agregar_form">
                ➕ Agregar respuesta
            </a>

            <a href="/citas">
                📅 Ver citas
            </a>

            <a href="/logout" class="logout">
                🚪 Cerrar sesión
            </a>

        </div>

    </body>

    </html>
    """


# =========================
# 🔥 CLIENTES
# =========================
@main.route("/clientes")
def ver_clientes():

    if "tipo" not in session:
        return redirect("/login")

    tipo = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(tipo)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT numero
                FROM clientes
                WHERE business_id = %s OR tipo = %s
                ORDER BY id DESC
            """, (business_id, tipo))
        else:
            cursor.execute("""
                SELECT numero
                FROM clientes
                WHERE tipo = %s
                ORDER BY id DESC
            """, (tipo,))

        datos = cursor.fetchall()

    except Exception as e:

        print("❌ ERROR CLIENTES:", str(e))
        datos = []

    conn.close()

    html = f"""
    <h2>👥 Clientes ({tipo})</h2>
    <hr>
    """

    if not datos:
        html += "No hay clientes aún"

    for row in datos:

        cliente = row[0]

        html += f"""
        <div style="
            background:white;
            padding:15px;
            margin-bottom:10px;
            border-radius:10px;
            box-shadow:0 2px 5px rgba(0,0,0,0.1);
        ">
            📱 {cliente}
        </div>
        """

    return html


# =========================
# 🔥 WEBHOOK
# =========================
@main.route("/webhook", methods=["POST"])
def webhook():

    try:

        raw_from = request.form.get("From", "")
        raw_to = request.form.get("To", "")
        raw_body = request.form.get("Body", "")

        user_number = normalizar_numero(raw_from)
        numero_twilio = normalizar_numero(raw_to)

        incoming_msg = (raw_body or "").strip()

        if not incoming_msg:
            incoming_msg = "hola"

        incoming_msg = incoming_msg.lower()

        print("🔥 WEBHOOK HIT")
        print(f"📩 MSG: {incoming_msg}")

        # =========================
        # 🔥 NEGOCIO
        # =========================
        negocio_info = obtener_negocio_por_numero_destino(numero_twilio) if numero_twilio else None
        business_id = negocio_info.get("business_id") if negocio_info else None

        if negocio_info and negocio_info.get("whatsapp_number"):
            negocio = normalizar_numero(negocio_info["whatsapp_number"]) or negocio_info["whatsapp_number"]
        else:
            negocio_cliente = obtener_negocio_por_cliente(user_number, business_id=business_id)
            negocio_cliente_norm = normalizar_numero(negocio_cliente) if negocio_cliente else None

            if negocio_cliente_norm and negocio_cliente_norm != numero_twilio:
                negocio = negocio_cliente_norm
            else:
                negocio = NUMERO_NEGOCIO_DEFAULT

            info_default = obtener_negocio_por_numero_destino(negocio)
            if info_default and info_default.get("business_id") is not None:
                business_id = info_default["business_id"]
            elif business_id is None and negocio:
                business_id = _resolver_business_id_desde_tipo(negocio)

        print(f"🏢 NEGOCIO: {negocio} | business_id: {business_id}")

        # =========================
        # 🔥 GUARDAR
        # =========================
        try:
            registrar_cliente(user_number, negocio, business_id=business_id)
        except Exception as err_cliente:
            if "clientes_numero_key" in str(err_cliente) or "duplicate key" in str(err_cliente).lower():
                print(f"ℹ️ Cliente {user_number} ya registrado, continuando...")
            else:
                raise

        guardar_usuario(
            user_number,
            incoming_msg,
            negocio,
            business_id=business_id
        )

        resp = MessagingResponse()
        msg = resp.message()

        # =========================
        # 🔥 ESTADO DB
        # =========================
        estado = obtener_estado(user_number, business_id=business_id)

        # =========================
        # 🔥 CONFIRMAR CITA
        # =========================
        if estado == "esperando_fecha":

            guardar_estado(user_number, "", business_id=business_id)

            guardar_cita(
                user_number,
                negocio,
                incoming_msg,
                business_id=business_id
            )

            msg.body(
                f"✅ Cita confirmada 🎉\n\n"
                f"📅 {incoming_msg}\n\n"
                "⏰ Te esperamos"
            )

            return str(resp)

        # =========================
        # 🔥 ACTIVAR CITA
        # =========================
        if incoming_msg == "3" or "cita" in incoming_msg:

            guardar_estado(
                user_number,
                "esperando_fecha",
                business_id=business_id
            )

            msg.body(
                "📅 Perfecto 👌\n\n"
                "Escribe fecha y hora:\n"
                "Ej: 10 mayo 3pm"
            )

            return str(resp)

        # =========================
        # 🔥 RESPUESTA
        # =========================
        respuesta = _buscar_respuesta_con_respaldo(
            negocio,
            incoming_msg,
            business_id=business_id
        )

        if not respuesta:

            respuesta = _buscar_respuesta_con_respaldo(
                negocio,
                "hola",
                business_id=business_id
            )

        if not respuesta:
            respuesta = "👋 Hola, el bot está activo"

        print(f"📋 RESPUESTA_ENCONTRADA: {bool(respuesta and respuesta != '👋 Hola, el bot está activo')}")

        msg.body(respuesta)

        print("✅ RESPUESTA ENVIADA")

        return str(resp)

    except Exception as e:

        print("❌ ERROR WEBHOOK:", str(e))

        resp = MessagingResponse()

        resp.message("❌ Error interno")

        return str(resp)


# =========================
# 🔥 CITAS
# =========================
@main.route("/citas")
def ver_citas():

    if "tipo" not in session:
        return redirect("/login")

    tipo = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(tipo)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT cliente, fecha, estado, creado
                FROM citas
                WHERE business_id = %s OR negocio = %s
                ORDER BY creado DESC
            """, (business_id, tipo))
        else:
            cursor.execute("""
                SELECT cliente, fecha, estado, creado
                FROM citas
                WHERE negocio = %s
                ORDER BY creado DESC
            """, (tipo,))

        datos = cursor.fetchall()

    except Exception as e:

        print("❌ ERROR CITAS:", str(e))
        datos = []

    conn.close()

    html = f"<h2>📅 Citas ({tipo})</h2><hr>"

    if not datos:
        html += "No hay citas aún"

    for cliente, fecha, estado, creado in datos:

        html += f"""
        <div style="
            background:white;
            padding:15px;
            margin-bottom:10px;
            border-radius:10px;
            box-shadow:0 2px 5px rgba(0,0,0,0.1);
        ">
            👤 {cliente}<br><br>
            📅 {fecha}<br><br>
            📌 {estado}<br><br>
            🕒 {creado}
        </div>
        """

    return html


# =========================
# 🔥 RESPUESTAS
# =========================
@main.route("/respuestas")
def ver_respuestas():

    if "tipo" not in session:
        return redirect("/login")

    numero = str(session["tipo"]).strip()
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(numero)

    print(f"🔥 SESSION TIPO: {numero}")

    datos = obtener_respuestas(numero, business_id=business_id)

    print(f"🔥 RESPUESTAS ENCONTRADAS: {datos}")

    html = f"""
    <h2>📋 Respuestas ({numero})</h2>
    <hr>
    """

    if not datos:
        html += """
        ⚠️ No hay respuestas aún<br><br>
        """

        html += f"""
        DEBUG tipo usado: {numero}
        """

        return html

    for palabra, respuesta in datos:

        html += f"""
        <div style="
            background:white;
            padding:20px;
            margin-bottom:15px;
            border-radius:12px;
            box-shadow:0 2px 8px rgba(0,0,0,0.08);
        ">

            <b>{palabra}</b><br><br>

            {respuesta}<br><br>

            <a href="/editar_form?palabra={palabra}">
                ✏️ Editar
            </a>

            <br><br>

            <a href="/eliminar?palabra={palabra}">
                ❌ Eliminar
            </a>

        </div>
        """

    return html


# =========================
# 🔥 AGREGAR RESPUESTA
# =========================
@main.route("/agregar_form")
def agregar_form():

    if "tipo" not in session:
        return redirect("/login")

    return """
    <h2>➕ Nueva respuesta</h2>

    <form action="/agregar">

        Palabra:<br>
        <input name="palabra"><br><br>

        Respuesta:<br>

        <textarea
            name="respuesta"
            rows="8"
            cols="40"></textarea><br><br>

        <button>
            Guardar
        </button>

    </form>
    """


@main.route("/agregar")
def agregar():

    if "tipo" not in session:
        return redirect("/login")

    numero = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(numero)

    palabra = request.args.get("palabra")
    respuesta = request.args.get("respuesta")

    if not palabra or not respuesta:
        return "❌ Faltan datos"

    guardar_respuesta(
        numero,
        palabra.lower().strip(),
        respuesta,
        business_id=business_id
    )

    return redirect("/respuestas")


# =========================
# 🔥 EDITAR RESPUESTA
# =========================
@main.route("/editar_form")
def editar_form():

    if "tipo" not in session:
        return redirect("/login")

    numero = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(numero)

    palabra = request.args.get("palabra")

    datos = obtener_respuestas(numero, business_id=business_id)

    respuesta_actual = ""

    for p, r in datos:

        if p == palabra:
            respuesta_actual = r
            break

    return f"""
    <h2>✏️ Editar respuesta</h2>

    <form action="/editar">

        <input
            type="hidden"
            name="palabra"
            value="{palabra}"
        >

        Palabra:<br><br>

        <b>{palabra}</b><br><br>

        Respuesta:<br><br>

        <textarea
            name="respuesta"
            rows="10"
            cols="50">{respuesta_actual}</textarea>

        <br><br>

        <button>
            Guardar cambios
        </button>

    </form>
    """


@main.route("/editar")
def editar():

    if "tipo" not in session:
        return redirect("/login")

    numero = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(numero)

    palabra = request.args.get("palabra")
    respuesta = request.args.get("respuesta")

    if not palabra or not respuesta:
        return "❌ Faltan datos"

    palabra_limpia = palabra.lower().strip()

    eliminar_respuesta(numero, palabra_limpia, business_id=business_id)

    guardar_respuesta(
        numero,
        palabra_limpia,
        respuesta,
        business_id=business_id
    )

    return redirect("/respuestas")


# =========================
# 🔥 ELIMINAR RESPUESTA
# =========================
@main.route("/eliminar")
def eliminar():

    if "tipo" not in session:
        return redirect("/login")

    numero = session["tipo"]
    business_id = session.get("business_id")
    if business_id is None:
        business_id = _resolver_business_id_desde_tipo(numero)

    palabra = request.args.get("palabra")

    eliminar_respuesta(
        numero,
        palabra,
        business_id=business_id
    )

    return redirect("/respuestas")


# =========================
# 🔥 ELIMINAR CLIENTE
# =========================
@main.route("/eliminar_cliente")
def eliminar_cliente_route():

    if "tipo" not in session:
        return redirect("/login")

    username = request.args.get("username")

    ok = eliminar_cliente(username)

    if not ok:
        return "❌ No encontrado"

    return "✅ Eliminado"
