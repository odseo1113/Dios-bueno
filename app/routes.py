import os
from flask import Blueprint, request, session, redirect, url_for, render_template_string
from twilio.twiml.messaging_response import MessagingResponse
from database import (
    normalizar_numero,
    obtener_numero_disponible,
    crear_cuenta,
    validar_login,
    guardar_respuesta,
    obtener_respuesta,
    listar_respuestas,
    eliminar_respuesta,
    registrar_cliente,
    obtener_negocio_por_cliente,
    listar_clientes,
    guardar_mensaje,
    establecer_estado,
    obtener_estado,
    limpiar_estado,
    guardar_cita,
    listar_citas,
    conectar
)

main = Blueprint("main", __name__)

NUMERO_NEGOCIO_DEFAULT = os.getenv("NUMERO_NEGOCIO_DEFAULT", "573229252177")

SERVICIOS_CANINA = {
    "1": "Baño completo",
    "2": "Corte de pelo",
    "3": "Corte de uñas",
    "4": "Limpieza de oídos",
    "5": "Combo completo (Baño + Corte + Uñas + Oídos)",
}

SERVICIOS_SALON = {
    "1": "Corte de cabello",
    "2": "Corte + Barba",
    "3": "Solo Barba",
    "4": "Cepillado / Planchado",
    "5": "Colorimetría / Tratamientos capilares",
    "6": "Manicure y pedicure",
}


def _es_canina(texto):
    t = (texto or "").lower()
    return any(p in t for p in ["canina", "perro", "mascota", "dog", "pet"])


def _resolver_business_id(numero_destino, numero_cliente):
    numero_destino = normalizar_numero(numero_destino)
    numero_cliente = normalizar_numero(numero_cliente)

    try:
        previo = obtener_negocio_por_cliente(numero_cliente)
        if previo and previo[0]:
            return int(previo[0]), previo[1] or numero_destino or NUMERO_NEGOCIO_DEFAULT
    except Exception as e:
        print(f"⚠️ Aviso resolviendo cliente previo: {e}")

    conn = conectar()
    cursor = conn.cursor()
    try:
        if numero_destino and "14155238886" not in numero_destino:
            cursor.execute("""
                SELECT id, whatsapp_number FROM businesses
                WHERE whatsapp_number = %s OR whatsapp_number LIKE %s
                ORDER BY id DESC LIMIT 1
            """, (numero_destino, f"%{numero_destino[-10:]}"))
            row = cursor.fetchone()
            if row:
                return int(row[0]), row[1]

        cursor.execute("SELECT id, whatsapp_number FROM businesses ORDER BY id DESC LIMIT 1")
        ultimo = cursor.fetchone()
        if ultimo:
            return int(ultimo[0]), ultimo[1] or NUMERO_NEGOCIO_DEFAULT
    finally:
        conn.close()

    return 1, NUMERO_NEGOCIO_DEFAULT


def _cargar_plantillas_iniciales(username, numero_negocio, business_id):
    es_canina = _es_canina(username)

    if es_canina:
        guardar_respuesta(
            numero_negocio,
            "hola",
            "👋 Hola, somos Peluquería Canina HappyDog 🐶✂️✨\n\n"
            "Dejamos a tu peludito limpio y hermoso 🧼🔥\n"
            "Tenemos disponibilidad HOY\n\n"
            "1️⃣ Servicios\n"
            "2️⃣ Precios\n"
            "3️⃣ Agendar cita\n"
            "4️⃣ Ubicación\n\n"
            "Responde con el número 👆",
            business_id=business_id
        )
        guardar_respuesta(
            numero_negocio,
            "1",
            "🐶 Nuestros servicios:\n\n"
            "1. Baño completo\n"
            "2. Corte de pelo\n"
            "3. Corte de uñas\n"
            "4. Limpieza de oídos\n"
            "5. Combo completo\n\n"
            "👉 Escribe *3* para agendar",
            business_id=business_id
        )
        guardar_respuesta(
            numero_negocio,
            "2",
            "💰 Precios:\n\n"
            "🐕 Pequeño: desde $25.000\n"
            "🐕 Mediano: desde $30.000\n"
            "🐕 Grande: desde $40.000\n\n"
            "👉 Escribe *3* para agendar",
            business_id=business_id
        )
        guardar_respuesta(
            numero_negocio,
            "4",
            "📍 Estamos ubicados en el centro, a dos cuadras del parque principal.\n\n"
            "👉 Escribe *3* para agendar",
            business_id=business_id
        )
    else:
        guardar_respuesta(
            numero_negocio,
            "hola",
            f"👋 ¡Hola! Bienvenido a *{username}* 💇‍♀️✂️✨\n\n"
            "Renueva tu estilo hoy con nuestros profesionales.\n\n"
            "1️⃣ Servicios\n"
            "2️⃣ Precios\n"
            "3️⃣ Agendar cita\n"
            "4️⃣ Ubicación y horarios\n\n"
            "Responde con el número 👆",
            business_id=business_id
        )
        guardar_respuesta(
            numero_negocio,
            "1",
            "✂️ Nuestros servicios:\n\n"
            "1. Corte de cabello\n"
            "2. Corte + Barba\n"
            "3. Solo Barba\n"
            "4. Cepillado / Planchado\n"
            "5. Colorimetría / Tratamientos capilares\n"
            "6. Manicure y pedicure\n\n"
            "👉 Escribe *3* para agendar tu turno",
            business_id=business_id
        )
        guardar_respuesta(
            numero_negocio,
            "2",
            "💰 Lista de precios:\n\n"
            "1. Corte de cabello: desde $20.000\n"
            "2. Corte + Barba: desde $30.000\n"
            "3. Solo Barba: desde $15.000\n"
            "4. Cepillado / Planchado: desde $25.000\n"
            "5. Colorimetría / Tratamientos: desde $45.000\n"
            "6. Manicure y pedicure: desde $22.000\n\n"
            "👉 Escribe *3* para agendar tu turno",
            business_id=business_id
        )
        guardar_respuesta(
            numero_negocio,
            "4",
            "📍 Ubicación: Calle Principal #10-20\n"
            "🕒 Horario: Lunes a Sábado de 9:00 AM a 7:00 PM\n\n"
            "👉 Escribe *3* para agendar",
            business_id=business_id
        )


def _obtener_info_negocio(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT COALESCE(NULLIF(name, ''), nombre, 'Negocio ' || id), COALESCE(tipo, ''), whatsapp_number
            FROM businesses
            WHERE id = %s
            LIMIT 1
        """, (business_id,))
        row = cursor.fetchone()
        if row:
            return row[0], row[1], row[2]
        return f"Negocio {business_id}", "", NUMERO_NEGOCIO_DEFAULT
    finally:
        conn.close()


def _menu_servicios_agendar(nombre_negocio, tipo_negocio):
    catalogo = SERVICIOS_CANINA if _es_canina(f"{nombre_negocio} {tipo_negocio}") else SERVICIOS_SALON
    lineas = [f"*{k}.* {v}" for k, v in catalogo.items()]
    return (
        "✂️ *¿Qué servicio necesitas?*\n"
        "Responde con el *número* del servicio:\n\n"
        + "\n".join(lineas)
        + "\n\n_(Escribe *cancelar* para salir)_"
    ), catalogo


@main.route("/")
def home():
    return "BOT OK 🚀"


@main.route("/webhook", methods=["POST"])
def webhook():
    resp = MessagingResponse()
    try:
        incoming_msg = (request.values.get("Body") or "").strip()
        from_raw = request.values.get("From", "")
        to_raw = request.values.get("To", "")

        user_number = normalizar_numero(from_raw)
        to_number = normalizar_numero(to_raw)
        texto_lower = incoming_msg.lower()

        if texto_lower.startswith("cambiar "):
            filtro = texto_lower.replace("cambiar ", "", 1).strip()
            conn = conectar()
            cursor = conn.cursor()
            try:
                cursor.execute("""
                    SELECT id, COALESCE(NULLIF(name, ''), nombre, 'Negocio ' || id), whatsapp_number
                    FROM businesses
                    WHERE LOWER(COALESCE(NULLIF(name, ''), nombre, '')) LIKE %s
                    ORDER BY id DESC LIMIT 1
                """, (f"%{filtro}%",))
                encontrado = cursor.fetchone()
                if encontrado:
                    nuevo_id, nuevo_nombre, nuevo_num = encontrado
                    nuevo_id = int(nuevo_id)
                    num_usar = nuevo_num or to_number or NUMERO_NEGOCIO_DEFAULT
                    registrar_cliente(user_number, num_usar, business_id=nuevo_id, forzar_negocio=True)
                    limpiar_estado(user_number, business_id=nuevo_id)
                    if not obtener_respuesta(num_usar, "hola", business_id=nuevo_id):
                        _cargar_plantillas_iniciales(nuevo_nombre, num_usar, nuevo_id)
                    reply_text = f"🔄 Cambiado al negocio: *{nuevo_nombre}*.\nEscribe *hola* para ver su menú."
                    guardar_mensaje(user_number, num_usar, reply_text, es_bot=True, business_id=nuevo_id)
                    resp.message(reply_text)
                    return str(resp)
                else:
                    reply_text = f"⚠️ No encontré ningún negocio con '{filtro}'. Escribe *hola* para continuar."
                    resp.message(reply_text)
                    return str(resp)
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        business_id, negocio = _resolver_business_id(to_number, user_number)
        nombre_negocio, tipo_negocio, num_negocio_db = _obtener_info_negocio(business_id)
        negocio = num_negocio_db or negocio or NUMERO_NEGOCIO_DEFAULT

        try:
            registrar_cliente(user_number, negocio, business_id=business_id, forzar_negocio=False)
            guardar_mensaje(user_number, negocio, incoming_msg, es_bot=False, business_id=business_id)
        except Exception as e_log:
            print(f"⚠️ Aviso registrando mensaje entrante: {e_log}")

        estado_actual = obtener_estado(user_number, business_id=business_id)

        if texto_lower in ["cancelar", "salir"]:
            limpiar_estado(user_number, business_id=business_id)
            reply_text = "❌ Agendamiento cancelado. Escribe *hola* para ver el menú principal."
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
            resp.message(reply_text)
            return str(resp)

        if texto_lower in ["menu", "menú"]:
            limpiar_estado(user_number, business_id=business_id)
            estado_actual = None

        if estado_actual == "esperando_servicio":
            _, catalogo = _menu_servicios_agendar(nombre_negocio, tipo_negocio)
            servicio_elegido = catalogo.get(texto_lower)
            if not servicio_elegido:
                for _, nombre_srv in catalogo.items():
                    if texto_lower == nombre_srv.lower():
                        servicio_elegido = nombre_srv
                        break
            if not servicio_elegido:
                reply_text = (
                    "⚠️ Opción de servicio no válida. Responde con el *número* del servicio "
                    "(por ejemplo *1*, *2*, *3*...) o escribe *cancelar*."
                )
                guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
                resp.message(reply_text)
                return str(resp)

            establecer_estado(user_number, negocio, f"esperando_fecha:{servicio_elegido}", business_id=business_id)
            reply_text = (
                f"✅ Servicio elegido: *{servicio_elegido}*\n\n"
                "📅 Días disponibles: *Lunes a Sábado* (Hoy, Mañana, Miércoles, Jueves, Viernes, Sábado).\n"
                "Escribe el *día y la hora* en que deseas venir (ejemplo: _Mañana a las 3:00 PM_):"
            )
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
            resp.message(reply_text)
            return str(resp)

        if estado_actual and estado_actual.startswith("esperando_fecha:"):
            servicio_elegido = estado_actual.split(":", 1)[1]
            detalle_cita = f"{servicio_elegido} - {incoming_msg}"
            guardar_cita(user_number, negocio, detalle_cita, business_id=business_id)
            limpiar_estado(user_number, business_id=business_id)
            reply_text = (
                "✅ ¡Cita agendada!\n\n"
                f"✂️ Servicio: *{servicio_elegido}*\n"
                f"📅 Fecha y hora: *{incoming_msg}*\n\n"
                "Te esperamos. Si deseas algo más, escribe *hola*."
            )
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
            resp.message(reply_text)
            return str(resp)

        if texto_lower == "3":
            establecer_estado(user_number, negocio, "esperando_servicio", business_id=business_id)
            reply_text, _ = _menu_servicios_agendar(nombre_negocio, tipo_negocio)
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
            resp.message(reply_text)
            return str(resp)

        respuesta_db = obtener_respuesta(negocio, texto_lower, business_id=business_id)

        if respuesta_db:
            reply_text = respuesta_db
        else:
            saludo_db = obtener_respuesta(negocio, "hola", business_id=business_id)
            if not saludo_db:
                _cargar_plantillas_iniciales(f"{nombre_negocio} {tipo_negocio}", negocio, business_id)
                saludo_db = obtener_respuesta(negocio, "hola", business_id=business_id)
            reply_text = saludo_db if saludo_db else "👋 Hola, el bot está activo. Escribe *hola* para ver las opciones."

        try:
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
        except Exception as e_bot:
            print(f"⚠️ Aviso guardando respuesta bot: {e_bot}")

        resp.message(reply_text)
        return str(resp)

    except Exception as e:
        print(f"❌ Error en webhook: {e}")
        resp.message(f"⚠️ Detalle técnico: {e}\nEscribe *hola* nuevamente.")
        return str(resp)


BASE_STYLE = """
<style>
    body { font-family: Arial, sans-serif; background: #f4f6f9; margin: 0; padding: 20px; color: #333; }
    .container { max-width: 700px; margin: auto; background: white; padding: 25px; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,0.08); }
    h2 { margin-top: 0; color: #1f2937; }
    input, textarea { width: 100%; padding: 10px; margin: 8px 0 15px; border: 1px solid #ccc; border-radius: 6px; box-sizing: border-box; }
    button, .btn { background: #2563eb; color: white; padding: 10px 16px; border: none; border-radius: 6px; cursor: pointer; text-decoration: none; display: inline-block; font-size: 14px; }
    .btn-secondary { background: #4b5563; }
    .btn-danger { background: #dc2626; padding: 6px 10px; font-size: 12px; }
    .card { border: 1px solid #e5e7eb; padding: 12px; border-radius: 6px; margin-bottom: 10px; background: #fafafa; }
    .nav { margin-bottom: 20px; display: flex; gap: 10px; flex-wrap: wrap; }
</style>
"""


@main.route("/registro", methods=["GET", "POST"])
def registro():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        numero_cliente = request.form.get("numero_cliente", "").strip() or NUMERO_NEGOCIO_DEFAULT

        if not username or not password:
            return render_template_string(
                BASE_STYLE + "<div class='container'>❌ Completa usuario y contraseña. <a href='/registro'>Volver</a></div>"
            )

        try:
            numero_asignado = obtener_numero_disponible() or NUMERO_NEGOCIO_DEFAULT
            business_id = crear_cuenta(username, password, numero_asignado, numero_cliente=numero_cliente)
            _cargar_plantillas_iniciales(username, numero_asignado, business_id)

            return render_template_string(BASE_STYLE + f"""
                <div class="container">
                    <h2>✅ BOT ACTIVADO</h2>
                    <p>Negocio <b>{username}</b> creado correctamente (ID: {business_id}).</p>
                    <p>Se cargaron las plantillas iniciales (<code>hola</code>, <code>1</code>, <code>2</code>, <code>4</code>).</p>
                    <a class="btn" href="/login">Ir al login</a>
                </div>
            """)
        except Exception as e:
            return render_template_string(BASE_STYLE + f"""
                <div class="container">
                    <h2>❌ Error al registrar</h2>
                    <pre style="white-space: pre-wrap;">{e}</pre>
                    <a class="btn btn-secondary" href="/registro">Volver</a>
                </div>
            """)

    return render_template_string(BASE_STYLE + """
        <div class="container">
            <h2>🚀 Registrar Negocio SaaS</h2>
            <p><small>Tip: Usa un nombre con "canina" o "dog" para cargar plantillas de mascotas, o cualquier otro nombre para peluquería humana.</small></p>
            <form method="POST">
                <label>Nombre del Negocio (Usuario):</label>
                <input type="text" name="username" placeholder="Ej: peluqueria canina o Salón Estilo" required>
                <label>Contraseña:</label>
                <input type="password" name="password" required>
                <label>Número WhatsApp:</label>
                <input type="text" name="numero_cliente" value="573229252177" required>
                <button type="submit">Registrarse</button>
            </form>
            <p><a href="/login">¿Ya tienes cuenta? Inicia sesión</a></p>
        </div>
    """)


@main.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        cuenta = validar_login(username, password)
        if cuenta:
            session["user_id"] = cuenta[0]
            session["username"] = cuenta[1]
            session["tipo"] = cuenta[2]
            session["business_id"] = cuenta[3]
            return redirect(url_for("main.panel"))

        return render_template_string(
            BASE_STYLE + "<div class='container'>❌ Usuario o clave incorrectos. <a href='/login'>Intentar de nuevo</a></div>"
        )

    return render_template_string(BASE_STYLE + """
        <div class="container">
            <h2>🔐 Login</h2>
            <form method="POST">
                <label>Usuario / Negocio:</label>
                <input type="text" name="username" required>
                <label>Password:</label>
                <input type="password" name="password" required>
                <button type="submit">Entrar</button>
            </form>
            <p><a href="/registro">Crear nuevo negocio</a></p>
        </div>
    """)


@main.route("/panel")
def panel():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>🤖 Panel SaaS WhatsApp</h2>
            <p>Negocio activo: <b>{session.get('username')}</b> (ID: {session.get('business_id')})</p>
            <div class="nav">
                <a class="btn" href="/respuestas">Ver respuestas</a>
                <a class="btn" href="/agregar_form">Agregar respuesta</a>
                <a class="btn" href="/citas">Ver citas</a>
                <a class="btn" href="/clientes">Ver clientes</a>
                <a class="btn btn-secondary" href="/logout">Cerrar sesión</a>
            </div>
        </div>
    """)


@main.route("/respuestas")
def ver_respuestas():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    biz_id = session["business_id"]
    lista = listar_respuestas(biz_id)
    items_html = ""
    for r_id, palabra, texto in lista:
        items_html += f"""
        <div class="card">
            <b>Palabra clave:</b> <code>{palabra}</code>
            <a class="btn btn-danger" style="float:right;" href="/eliminar_respuesta/{r_id}">Eliminar</a>
            <pre style="white-space: pre-wrap; font-family: inherit; margin-top: 8px;">{texto}</pre>
        </div>
        """

    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>📋 Respuestas de {session.get('username')}</h2>
            <div class="nav">
                <a class="btn" href="/agregar_form">+ Nueva respuesta</a>
                <a class="btn btn-secondary" href="/panel">Volver al panel</a>
            </div>
            {items_html or '<p>No hay respuestas guardadas aún.</p>'}
        </div>
    """)


@main.route("/agregar_form", methods=["GET", "POST"])
def agregar_form():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    if request.method == "POST":
        palabra = request.form.get("palabra", "").strip().lower()
        respuesta = request.form.get("respuesta", "").strip()
        if palabra and respuesta:
            guardar_respuesta(
                session.get("tipo", NUMERO_NEGOCIO_DEFAULT),
                palabra,
                respuesta,
                business_id=session["business_id"]
            )
            return redirect(url_for("main.ver_respuestas"))

    return render_template_string(BASE_STYLE + """
        <div class="container">
            <h2>➕ Agregar / Editar Respuesta</h2>
            <form method="POST">
                <label>Palabra clave (ej: hola, 1, 2, 4):</label>
                <input type="text" name="palabra" required>
                <label>Respuesta del bot:</label>
                <textarea name="respuesta" rows="6" required></textarea>
                <button type="submit">Guardar</button>
                <a class="btn btn-secondary" href="/panel">Cancelar</a>
            </form>
        </div>
    """)


@main.route("/eliminar_respuesta/<int:respuesta_id>")
def borrar_respuesta(respuesta_id):
    if "business_id" not in session:
        return redirect(url_for("main.login"))
    eliminar_respuesta(respuesta_id, session["business_id"])
    return redirect(url_for("main.ver_respuestas"))


@main.route("/citas")
def ver_citas():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    citas = listar_citas(session["business_id"])
    rows = "".join(
        f"<div class='card'><b>Cliente:</b> {c[1]} | <b>Servicio y fecha:</b> {c[2]} | <b>Estado:</b> {c[3]}</div>"
        for c in citas
    )
    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>📅 Citas Agendadas</h2>
            <div class="nav"><a class="btn btn-secondary" href="/panel">Volver al panel</a></div>
            {rows or '<p>No hay citas registradas aún.</p>'}
        </div>
    """)


@main.route("/clientes")
def ver_clientes():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    clientes = listar_clientes(session["business_id"])
    rows = "".join(
        f"<div class='card'><b>Número:</b> {cl[1]} | <b>Última interacción:</b> {cl[3]}</div>"
        for cl in clientes
    )
    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>👥 Clientes</h2>
            <div class="nav"><a class="btn btn-secondary" href="/panel">Volver al panel</a></div>
            {rows or '<p>No hay clientes registrados aún.</p>'}
        </div>
    """)


@main.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("main.login"))
