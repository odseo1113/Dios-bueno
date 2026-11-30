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
    actualizar_estado_cita,
    listar_citas,
    obtener_resumen_ingresos,
    inicializar_servicios_defecto,
    listar_servicios,
    agregar_servicio,
    eliminar_servicio,
    conectar
)

main = Blueprint("main", __name__)

NUMERO_NEGOCIO_DEFAULT = os.getenv("NUMERO_NEGOCIO_DEFAULT", "573229252177")


def _formato_cop(valor):
    try:
        return f"${int(round(float(valor))):,}".replace(",", ".")
    except Exception:
        return "$0"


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


def _sincronizar_plantillas_servicios(nombre_negocio, numero_negocio, business_id):
    es_canina = _es_canina(nombre_negocio)
    inicializar_servicios_defecto(business_id, es_canina=es_canina)
    servicios = listar_servicios(business_id)

    if servicios:
        lista_srv = "\n".join(f"{idx}. {s[1]}" for idx, s in enumerate(servicios, start=1))
        lista_pre = "\n".join(f"{idx}. {s[1]}: *{_formato_cop(s[2])}*" for idx, s in enumerate(servicios, start=1))
    else:
        lista_srv = "1. Servicio general"
        lista_pre = "1. Servicio general: *$20.000*"

    icono = "🐶" if es_canina else "✂️"
    guardar_respuesta(
        numero_negocio,
        "1",
        f"{icono} Nuestros servicios:\n\n{lista_srv}\n\n👉 Escribe *3* para agendar tu turno",
        business_id=business_id
    )
    guardar_respuesta(
        numero_negocio,
        "2",
        f"💰 Lista de precios:\n\n{lista_pre}\n\n👉 Escribe *3* para agendar tu turno",
        business_id=business_id
    )


def _cargar_plantillas_iniciales(username, numero_negocio, business_id):
    es_canina = _es_canina(username)
    inicializar_servicios_defecto(business_id, es_canina=es_canina)

    if es_canina:
        guardar_respuesta(
            numero_negocio,
            "hola",
            f"👋 Hola, somos *{username}* 🐶✂️✨\n\n"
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
            "4",
            "📍 Ubicación: Calle Principal #10-20\n"
            "🕒 Horario: Lunes a Sábado de 9:00 AM a 7:00 PM\n\n"
            "👉 Escribe *3* para agendar",
            business_id=business_id
        )

    _sincronizar_plantillas_servicios(username, numero_negocio, business_id)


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


def _menu_servicios_agendar(business_id, nombre_negocio, tipo_negocio):
    inicializar_servicios_defecto(business_id, es_canina=_es_canina(f"{nombre_negocio} {tipo_negocio}"))
    servicios = listar_servicios(business_id)
    catalogo = {}
    lineas = []
    for idx, s in enumerate(servicios, start=1):
        key = str(idx)
        catalogo[key] = (s[1], float(s[2]))
        lineas.append(f"*{key}.* {s[1]} ({_formato_cop(s[2])})")

    texto = (
        "✂️ *¿Qué servicio necesitas?*\n"
        "Responde con el *número* del servicio:\n\n"
        + "\n".join(lineas)
        + "\n\n_(Escribe *cancelar* para salir)_"
    )
    return texto, catalogo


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
            _, catalogo = _menu_servicios_agendar(business_id, nombre_negocio, tipo_negocio)
            elegido = catalogo.get(texto_lower)
            if not elegido:
                for _, (nombre_srv, precio_srv) in catalogo.items():
                    if texto_lower == nombre_srv.lower():
                        elegido = (nombre_srv, precio_srv)
                        break
            if not elegido:
                reply_text = (
                    "⚠️ Opción de servicio no válida. Responde con el *número* del servicio "
                    "(por ejemplo *1*, *2*, *3*...) o escribe *cancelar*."
                )
                guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
                resp.message(reply_text)
                return str(resp)

            servicio_nombre, servicio_precio = elegido
            establecer_estado(
                user_number,
                negocio,
                f"esperando_fecha|{servicio_nombre}|{servicio_precio}",
                business_id=business_id
            )
            reply_text = (
                f"✅ Servicio elegido: *{servicio_nombre}* ({_formato_cop(servicio_precio)})\n\n"
                "📅 Días disponibles: *Lunes a Sábado* (Hoy, Mañana, Miércoles, Jueves, Viernes, Sábado).\n"
                "Escribe el *día y la hora* en que deseas venir (ejemplo: _Mañana a las 3:00 PM_):"
            )
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
            resp.message(reply_text)
            return str(resp)

        if estado_actual and (estado_actual.startswith("esperando_fecha|") or estado_actual.startswith("esperando_fecha:")):
            if estado_actual.startswith("esperando_fecha|"):
                partes = estado_actual.split("|")
                servicio_nombre = partes[1]
                servicio_precio = float(partes[2]) if len(partes) > 2 else 0
            else:
                servicio_nombre = estado_actual.split(":", 1)[1]
                servicio_precio = 0

            guardar_cita(
                user_number,
                negocio,
                incoming_msg,
                business_id=business_id,
                servicio=servicio_nombre,
                precio=servicio_precio,
                estado="pendiente"
            )
            limpiar_estado(user_number, business_id=business_id)
            reply_text = (
                "✅ ¡Cita agendada!\n\n"
                f"✂️ Servicio: *{servicio_nombre}*\n"
                f"💵 Valor: *{_formato_cop(servicio_precio)}*\n"
                f"📅 Fecha y hora: *{incoming_msg}*\n\n"
                "Te esperamos. Si deseas algo más, escribe *hola*."
            )
            guardar_mensaje(user_number, negocio, reply_text, es_bot=True, business_id=business_id)
            resp.message(reply_text)
            return str(resp)

        if texto_lower == "3":
            establecer_estado(user_number, negocio, "esperando_servicio", business_id=business_id)
            reply_text, _ = _menu_servicios_agendar(business_id, nombre_negocio, tipo_negocio)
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
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
    body { font-family: Arial, sans-serif; background: #f4f6f9; margin: 0; padding: 14px; color: #1f2937; }
    .container { max-width: 760px; margin: auto; background: white; padding: 20px; border-radius: 12px; box-shadow: 0 2px 12px rgba(0,0,0,0.08); }
    h2 { margin-top: 0; color: #111827; font-size: 22px; }
    input, textarea, select { width: 100%; padding: 10px; margin: 6px 0 14px; border: 1px solid #d1d5db; border-radius: 8px; box-sizing: border-box; font-size: 15px; }
    button, .btn { background: #2563eb; color: white; padding: 10px 14px; border: none; border-radius: 8px; cursor: pointer; text-decoration: none; display: inline-block; font-size: 14px; font-weight: bold; }
    .btn-success { background: #059669; }
    .btn-secondary { background: #4b5563; }
    .btn-danger { background: #dc2626; padding: 6px 10px; font-size: 12px; }
    .card { border: 1px solid #e5e7eb; padding: 14px; border-radius: 8px; margin-bottom: 10px; background: #fafafa; }
    .nav { margin-bottom: 18px; display: flex; gap: 8px; flex-wrap: wrap; }
    .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 18px; }
    .kpi { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; }
    .kpi-title { font-size: 12px; color: #64748b; text-transform: uppercase; font-weight: bold; }
    .kpi-val { font-size: 20px; font-weight: bold; color: #0f172a; margin-top: 4px; }
    .kpi-green { border-left: 4px solid #10b981; }
    .kpi-amber { border-left: 4px solid #f59e0b; }
    .kpi-blue { border-left: 4px solid #3b82f6; }
    .badge { padding: 3px 8px; border-radius: 12px; font-size: 12px; font-weight: bold; }
    .badge-pendiente { background: #fef3c7; color: #92400e; }
    .badge-completada { background: #d1fae5; color: #065f46; }
    .badge-cancelada { background: #fee2e2; color: #991b1b; }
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
                    <h2>✅ BOT Y CONTROL DE CAJA ACTIVADOS</h2>
                    <p>Negocio <b>{username}</b> creado correctamente (ID: {business_id}).</p>
                    <p>Se cargaron los servicios con precios y las respuestas automáticas.</p>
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
            <h2>🚀 Registrar Negocio</h2>
            <p><small>Tip: Usa un nombre con "canina" o "dog" para cargar servicios de mascotas, o cualquier otro nombre para salón/barbería.</small></p>
            <form method="POST">
                <label>Nombre del Negocio (Usuario):</label>
                <input type="text" name="username" placeholder="Ej: Salon Estilo o Peluqueria Canina" required>
                <label>Contraseña:</label>
                <input type="password" name="password" required>
                <label>Número WhatsApp del Negocio:</label>
                <input type="text" name="numero_cliente" value="573229252177" required>
                <button type="submit">Crear Negocio</button>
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
            <h2>🔐 Acceso al Panel del Negocio</h2>
            <form method="POST">
                <label>Usuario / Negocio:</label>
                <input type="text" name="username" required>
                <label>Contraseña:</label>
                <input type="password" name="password" required>
                <button type="submit">Entrar al Panel</button>
            </form>
            <p><a href="/registro">Registrar nuevo negocio</a></p>
        </div>
    """)


@main.route("/panel")
def panel():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    biz_id = session["business_id"]
    username = session.get("username", "")
    inicializar_servicios_defecto(biz_id, es_canina=_es_canina(username))
    resumen = obtener_resumen_ingresos(biz_id)

    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>📊 Control Diario - {username}</h2>
            <div class="kpi-grid">
                <div class="kpi kpi-green">
                    <div class="kpi-title">Cobrado Hoy</div>
                    <div class="kpi-val">{_formato_cop(resumen['cobrado_hoy'])}</div>
                </div>
                <div class="kpi kpi-amber">
                    <div class="kpi-title">Por Cobrar Hoy</div>
                    <div class="kpi-val">{_formato_cop(resumen['pendiente_hoy'])}</div>
                </div>
                <div class="kpi kpi-blue">
                    <div class="kpi-title">Citas Hoy</div>
                    <div class="kpi-val">{resumen['citas_hoy']}</div>
                </div>
                <div class="kpi">
                    <div class="kpi-title">Total Acumulado</div>
                    <div class="kpi-val">{_formato_cop(resumen['cobrado_total'])}</div>
                </div>
            </div>

            <div class="nav">
                <a class="btn btn-success" href="/citas">📅 Citas y Caja</a>
                <a class="btn" href="/servicios">✂️ Servicios y Precios</a>
                <a class="btn" href="/respuestas">💬 Respuestas Bot</a>
                <a class="btn" href="/clientes">👥 Clientes</a>
                <a class="btn btn-secondary" href="/logout">Salir</a>
            </div>
        </div>
    """)


@main.route("/servicios", methods=["GET", "POST"])
def ver_servicios():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    biz_id = session["business_id"]
    username = session.get("username", "")
    num_neg = session.get("tipo", NUMERO_NEGOCIO_DEFAULT)
    inicializar_servicios_defecto(biz_id, es_canina=_es_canina(username))

    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        precio = request.form.get("precio", "0").strip()
        if nombre and precio:
            agregar_servicio(biz_id, nombre, precio)
            _sincronizar_plantillas_servicios(username, num_neg, biz_id)
            return redirect(url_for("main.ver_servicios"))

    lista = listar_servicios(biz_id)
    items_html = ""
    for idx, s in enumerate(lista, start=1):
        items_html += f"""
        <div class="card">
            <b>{idx}. {s[1]}</b> — <span style="color:#059669; font-weight:bold;">{_formato_cop(s[2])}</span>
            <a class="btn btn-danger" style="float:right;" href="/eliminar_servicio/{s[0]}">Eliminar</a>
        </div>
        """

    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>✂️ Servicios y Precios - {username}</h2>
            <p><small>Los cambios que hagas aquí se actualizan automáticamente en el bot de WhatsApp.</small></p>
            <div class="nav"><a class="btn btn-secondary" href="/panel">Volver al panel</a></div>
            <form method="POST" class="card">
                <label>Nombre del servicio:</label>
                <input type="text" name="nombre" placeholder="Ej: Corte + Cejas" required>
                <label>Precio (COP):</label>
                <input type="number" name="precio" placeholder="Ej: 25000" required>
                <button type="submit">+ Agregar servicio</button>
            </form>
            {items_html or '<p>No hay servicios registrados.</p>'}
        </div>
    """)


@main.route("/eliminar_servicio/<int:servicio_id>")
def borrar_servicio(servicio_id):
    if "business_id" not in session:
        return redirect(url_for("main.login"))
    biz_id = session["business_id"]
    eliminar_servicio(servicio_id, biz_id)
    _sincronizar_plantillas_servicios(session.get("username", ""), session.get("tipo", NUMERO_NEGOCIO_DEFAULT), biz_id)
    return redirect(url_for("main.ver_servicios"))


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
            <h2>💬 Respuestas de {session.get('username')}</h2>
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
                <label>Palabra clave (ej: hola, 4):</label>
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


@main.route("/citas", methods=["GET", "POST"])
def ver_citas():
    if "business_id" not in session:
        return redirect(url_for("main.login"))

    biz_id = session["business_id"]
    username = session.get("username", "")
    num_neg = session.get("tipo", NUMERO_NEGOCIO_DEFAULT)

    if request.method == "POST":
        cliente_manual = request.form.get("cliente", "").strip() or "Cliente Presencial"
        servicio_id = request.form.get("servicio_id", "")
        servicios = {str(s[0]): (s[1], float(s[2])) for s in listar_servicios(biz_id)}
        srv_nombre, srv_precio = servicios.get(servicio_id, ("Servicio general", 0))
        guardar_cita(
            cliente_manual,
            num_neg,
            "Atención directa en local",
            business_id=biz_id,
            servicio=srv_nombre,
            precio=srv_precio,
            estado="completada"
        )
        return redirect(url_for("main.ver_citas"))

    resumen = obtener_resumen_ingresos(biz_id)
    citas = listar_citas(biz_id)
    servicios = listar_servicios(biz_id)
    opciones_srv = "".join(f"<option value='{s[0]}'>{s[1]} ({_formato_cop(s[2])})</option>" for s in servicios)

    rows = ""
    for c in citas:
        c_id, c_cli, c_srv, c_pre, c_fec, c_est, _ = c
        badge_cls = f"badge-{c_est}" if c_est in ["pendiente", "completada", "cancelada"] else "badge-pendiente"
        acciones = ""
        if c_est == "pendiente":
            acciones = f"""
            <div style="margin-top:8px;">
                <a class="btn btn-success" style="padding:6px 10px; font-size:12px;" href="/cita_estado/{c_id}/completada">✅ Marcar Cobrada</a>
                <a class="btn btn-danger" href="/cita_estado/{c_id}/cancelada">❌ Cancelar</a>
            </div>
            """
        rows += f"""
        <div class="card">
            <div><b>Cliente:</b> {c_cli} <span class="badge {badge_cls}" style="float:right;">{c_est.upper()}</span></div>
            <div style="margin-top:4px;"><b>Servicio:</b> {c_srv or 'Cita agendada'} — <b style="color:#059669;">{_formato_cop(c_pre)}</b></div>
            <div style="margin-top:4px;"><b>Fecha/Hora:</b> {c_fec}</div>
            {acciones}
        </div>
        """

    return render_template_string(BASE_STYLE + f"""
        <div class="container">
            <h2>📅 Citas y Control de Caja - {username}</h2>
            <div class="nav"><a class="btn btn-secondary" href="/panel">Volver al panel</a></div>

            <div class="kpi-grid">
                <div class="kpi kpi-green">
                    <div class="kpi-title">Cobrado Hoy</div>
                    <div class="kpi-val">{_formato_cop(resumen['cobrado_hoy'])}</div>
                </div>
                <div class="kpi kpi-amber">
                    <div class="kpi-title">Por Cobrar Hoy</div>
                    <div class="kpi-val">{_formato_cop(resumen['pendiente_hoy'])}</div>
                </div>
                <div class="kpi">
                    <div class="kpi-title">Total Cobrado</div>
                    <div class="kpi-val">{_formato_cop(resumen['cobrado_total'])}</div>
                </div>
            </div>

            <form method="POST" class="card">
                <b>➕ Registrar venta / servicio presencial rápido</b>
                <input type="text" name="cliente" placeholder="Nombre o celular del cliente (opcional)">
                <select name="servicio_id">{opciones_srv}</select>
                <button type="submit" class="btn-success">Registrar como Cobrado</button>
            </form>

            {rows or '<p>No hay citas registradas aún.</p>'}
        </div>
    """)


@main.route("/cita_estado/<int:cita_id>/<nuevo_estado>")
def cambiar_estado_cita(cita_id, nuevo_estado):
    if "business_id" not in session:
        return redirect(url_for("main.login"))
    if nuevo_estado in ["pendiente", "completada", "cancelada"]:
        actualizar_estado_cita(cita_id, nuevo_estado, session["business_id"])
    return redirect(url_for("main.ver_citas"))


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
