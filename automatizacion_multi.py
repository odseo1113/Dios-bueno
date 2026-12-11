import json
import os
from datetime import date, datetime, time, timedelta
import psycopg2
from flask import Blueprint, redirect, render_template_string, request
from twilio.twiml.messaging_response import MessagingResponse

multi_bp = Blueprint("multi_bp", __name__)

MESES_ES = {
    1: "ene", 2: "feb", 3: "mar", 4: "abr", 5: "may", 6: "jun",
    7: "jul", 8: "ago", 9: "sep", 10: "oct", 11: "nov", 12: "dic",
}
DIAS_ES = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


def get_db_connection():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("Falta la variable de entorno DATABASE_URL")
    return psycopg2.connect(database_url)


def _cols_tabla(cur, tabla: str) -> set:
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s;
        """,
        (tabla,),
    )
    return {r[0] for r in cur.fetchall()}


def inicializar_esquema_multi():
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS tenants (
                        id SERIAL PRIMARY KEY,
                        nombre TEXT NOT NULL,
                        tipo_nicho VARCHAR(40) NOT NULL DEFAULT 'salon',
                        demo_activo BOOLEAN NOT NULL DEFAULT FALSE,
                        creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS demo_activo BOOLEAN NOT NULL DEFAULT FALSE;")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS tipo_nicho VARCHAR(40) NOT NULL DEFAULT 'salon';")

                cur.execute("ALTER TABLE servicios ADD COLUMN IF NOT EXISTS tenant_id INTEGER;")
                cur.execute("ALTER TABLE servicios ADD COLUMN IF NOT EXISTS duracion_min INTEGER NOT NULL DEFAULT 30;")
                cols_srv = _cols_tabla(cur, "servicios")
                if "business_id" in cols_srv:
                    cur.execute("UPDATE servicios SET tenant_id = business_id WHERE tenant_id IS NULL AND business_id IS NOT NULL;")

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS profesionales (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL,
                        nombre VARCHAR(120) NOT NULL,
                        especialidad VARCHAR(120) DEFAULT 'General',
                        activo BOOLEAN NOT NULL DEFAULT TRUE
                    );
                """)

                for ddl in [
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS tenant_id INTEGER;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS cliente_telefono VARCHAR(50);",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS servicio_nombre TEXT;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS hora_inicio TIMESTAMP;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS duracion_total_min INTEGER NOT NULL DEFAULT 30;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS hora_fin TIMESTAMP;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS profesional_id INTEGER;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS alerta_cancelacion BOOLEAN NOT NULL DEFAULT FALSE;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS reflejado_en_chat BOOLEAN NOT NULL DEFAULT FALSE;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS estado VARCHAR(30) NOT NULL DEFAULT 'pendiente';",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS monto NUMERIC(12, 2) NOT NULL DEFAULT 0;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS pagado BOOLEAN NOT NULL DEFAULT FALSE;",
                ]:
                    cur.execute(ddl)

                cols_citas = _cols_tabla(cur, "citas")
                if "business_id" in cols_citas:
                    cur.execute("UPDATE citas SET tenant_id = business_id WHERE tenant_id IS NULL AND business_id IS NOT NULL;")
                if "cliente" in cols_citas:
                    cur.execute("UPDATE citas SET cliente_telefono = cliente WHERE cliente_telefono IS NULL AND cliente IS NOT NULL;")
                if "servicio" in cols_citas:
                    cur.execute("UPDATE citas SET servicio_nombre = servicio WHERE servicio_nombre IS NULL AND servicio IS NOT NULL;")
                if "creado" in cols_citas:
                    cur.execute("UPDATE citas SET hora_inicio = COALESCE(creado, CURRENT_TIMESTAMP) WHERE hora_inicio IS NULL;")
                else:
                    cur.execute("UPDATE citas SET hora_inicio = CURRENT_TIMESTAMP WHERE hora_inicio IS NULL;")
                if "precio" in cols_citas:
                    cur.execute("UPDATE citas SET monto = COALESCE(precio, 0) WHERE monto = 0 AND precio IS NOT NULL AND precio > 0;")
                cur.execute("UPDATE citas SET pagado = TRUE WHERE estado = 'completada' AND pagado = FALSE;")

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS sesiones_chat (
                        id SERIAL PRIMARY KEY,
                        telefono VARCHAR(40) NOT NULL,
                        tenant_id INTEGER NOT NULL,
                        paso VARCHAR(50) NOT NULL DEFAULT 'inicio',
                        datos_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        actualizado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (telefono, tenant_id)
                    );
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS pqrs_casos (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL,
                        telefono VARCHAR(40) NOT NULL,
                        unidad VARCHAR(80) DEFAULT 'Sin unidad',
                        descripcion TEXT NOT NULL,
                        estado VARCHAR(30) NOT NULL DEFAULT 'abierto',
                        creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                """)

                cols_biz = _cols_tabla(cur, "businesses")
                if cols_biz:
                    expr_nombre = "COALESCE(NULLIF(name, ''), 'Negocio ' || id)"
                    if "name" in cols_biz and "nombre" in cols_biz:
                        expr_nombre = "COALESCE(NULLIF(name, ''), NULLIF(nombre, ''), 'Negocio ' || id)"
                    elif "nombre" in cols_biz:
                        expr_nombre = "COALESCE(NULLIF(nombre, ''), 'Negocio ' || id)"

                    partes_texto = []
                    for c in ("tipo", "name", "nombre"):
                        if c in cols_biz:
                            partes_texto.append(f"COALESCE({c}, '')")
                    expr_texto = " || ' ' || ".join(partes_texto) if partes_texto else "''"

                    cur.execute(f"""
                        INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo)
                        SELECT
                            id,
                            {expr_nombre},
                            CASE
                                WHEN LOWER({expr_texto}) ~ '(conjunto|residencial|condominio|torre|apartamento|apto|porteria|portería)'
                                    THEN 'conjunto'
                                WHEN LOWER({expr_texto}) ~ '(canina|perro|mascota|dog|pet)'
                                    THEN 'canina'
                                ELSE 'salon'
                            END,
                            FALSE
                        FROM businesses
                        ON CONFLICT (id) DO NOTHING;
                    """)

                cur.execute("""
                    SELECT setval(
                        pg_get_serial_sequence('tenants', 'id'),
                        COALESCE((SELECT MAX(id) FROM tenants), 0) + 1,
                        false
                    );
                """)

                cur.execute("""
                    INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo)
                    SELECT
                        COALESCE((SELECT MAX(id) FROM tenants), 0) + 1,
                        'Conjunto Residencial Demo',
                        'conjunto',
                        FALSE
                    WHERE NOT EXISTS (SELECT 1 FROM tenants WHERE tipo_nicho = 'conjunto');
                """)

                cur.execute("""
                    SELECT setval(
                        pg_get_serial_sequence('tenants', 'id'),
                        COALESCE((SELECT MAX(id) FROM tenants), 0) + 1,
                        false
                    );
                """)

                cur.execute("SELECT COUNT(*) FROM tenants WHERE demo_activo = TRUE;")
                if cur.fetchone()[0] == 0:
                    cur.execute("""
                        UPDATE tenants SET demo_activo = TRUE
                        WHERE id = (SELECT id FROM tenants ORDER BY id ASC LIMIT 1);
                    """)

                cur.execute("SELECT id, nombre, tipo_nicho FROM tenants;")
                for tid, tnombre, tnicho in cur.fetchall():
                    cur.execute("SELECT COUNT(*) FROM profesionales WHERE tenant_id = %s;", (tid,))
                    if cur.fetchone()[0] == 0:
                        esp = "Administración / Zonas" if tnicho == "conjunto" else "General"
                        cur.execute(
                            "INSERT INTO profesionales (tenant_id, nombre, especialidad, activo) VALUES (%s, %s, %s, TRUE);",
                            (tid, f"Operador {tnombre}", esp),
                        )

                    if tnicho == "conjunto":
                        cur.execute("SELECT COUNT(*) FROM servicios WHERE COALESCE(tenant_id, business_id) = %s;", (tid,))
                        if cur.fetchone()[0] == 0:
                            zonas = [
                                ("Salón Comunal", 120, 80000),
                                ("Zona BBQ / Terraza", 90, 40000),
                                ("Cancha Múltiple", 60, 0),
                                ("Reserva de Ascensor / Trasteo", 180, 0),
                            ]
                            for z_nom, z_dur, z_pre in zonas:
                                cur.execute(
                                    """
                                    INSERT INTO servicios (tenant_id, nombre, duracion_min, precio, activo)
                                    VALUES (%s, %s, %s, %s, TRUE);
                                    """,
                                    (tid, z_nom, z_dur, z_pre),
                                )
    finally:
        conn.close()


def etiqueta_fecha_corta(d: date) -> str:
    return f"{DIAS_ES[d.weekday()]} {d.day} {MESES_ES[d.month]}"


def obtener_tenant_activo(cur):
    cur.execute(
        """
        SELECT id, nombre, tipo_nicho
        FROM tenants
        WHERE demo_activo = TRUE
        ORDER BY id ASC
        LIMIT 1;
        """
    )
    row = cur.fetchone()
    if row:
        return {"id": row[0], "nombre": row[1], "tipo_nicho": (row[2] or "salon").lower()}

    cur.execute("SELECT id, nombre, tipo_nicho FROM tenants ORDER BY id ASC LIMIT 1;")
    fallback = cur.fetchone()
    if fallback:
        return {"id": fallback[0], "nombre": fallback[1], "tipo_nicho": (fallback[2] or "salon").lower()}

    return {"id": 1, "nombre": "Demo General", "tipo_nicho": "salon"}


def cambiar_tenant_demo(tenant_id_elegido: int):
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE tenants SET demo_activo = FALSE;")
                cur.execute(
                    "UPDATE tenants SET demo_activo = TRUE WHERE id = %s;",
                    (int(tenant_id_elegido),),
                )
                cur.execute("DELETE FROM sesiones_chat;")
    finally:
        conn.close()


def obtener_horas_disponibles(
    cur,
    tenant_id: int,
    fecha_obj: date,
    duracion_min: int,
    apertura: time = time(8, 0),
    cierre: time = time(19, 0),
    paso_min: int = 30,
):
    inicio_jornada = datetime.combine(fecha_obj, apertura)
    fin_jornada = datetime.combine(fecha_obj, cierre)
    duracion = timedelta(minutes=int(duracion_min))
    paso = timedelta(minutes=int(paso_min))

    cur.execute(
        """
        SELECT id
        FROM profesionales
        WHERE tenant_id = %s AND activo = TRUE
        ORDER BY id ASC;
        """,
        (tenant_id,),
    )
    profesionales = [r[0] for r in cur.fetchall()] or [1]

    cur.execute(
        """
        SELECT profesional_id,
               hora_inicio,
               COALESCE(hora_fin, hora_inicio + (duracion_total_min * INTERVAL '1 minute')) AS hora_fin
        FROM citas
        WHERE COALESCE(tenant_id, business_id) = %s
          AND hora_inicio IS NOT NULL
          AND DATE(hora_inicio) = %s
          AND estado NOT IN ('cancelada', 'no_asistio');
        """,
        (tenant_id, fecha_obj),
    )

    ocupadas_por_prof = {pid: [] for pid in profesionales}
    ocupadas_sin_prof = []

    for prof_id, h_ini, h_fin in cur.fetchall():
        if prof_id in ocupadas_por_prof:
            ocupadas_por_prof[prof_id].append((h_ini, h_fin))
        else:
            ocupadas_sin_prof.append((h_ini, h_fin))

    libres = []
    candidato = inicio_jornada

    while candidato + duracion <= fin_jornada:
        fin_candidato = candidato + duracion

        if ocupadas_sin_prof and any(
            candidato < f and fin_candidato > i for i, f in ocupadas_sin_prof
        ):
            candidato += paso
            continue

        prof_asignado = None
        for pid in profesionales:
            cruce = any(
                candidato < f and fin_candidato > i
                for i, f in ocupadas_por_prof[pid]
            )
            if not cruce:
                prof_asignado = pid
                break

        if prof_asignado is not None:
            libres.append({
                "hora": candidato.strftime("%H:%M"),
                "hora_fin": fin_candidato.strftime("%H:%M"),
                "dt_inicio": candidato,
                "dt_fin": fin_candidato,
                "profesional_id": prof_asignado,
            })

        candidato += paso

    return libres


def obtener_calendario_dias(cur, tenant_id: int, duracion_min: int, dias_adelante: int = 7):
    hoy = date.today()
    dias = []
    for offset in range(dias_adelante):
        d = hoy + timedelta(days=offset)
        horas = obtener_horas_disponibles(cur, tenant_id, d, duracion_min)
        dias.append({
            "fecha": d.isoformat(),
            "etiqueta": etiqueta_fecha_corta(d),
            "cupos": len(horas),
            "horas": horas,
        })
    return dias


def formatear_calendario(titulo_servicio: str, duracion_min: int, dias: list) -> str:
    dur_txt = f"{duracion_min // 60}h" if duracion_min >= 60 and duracion_min % 60 == 0 else f"{duracion_min} min"
    lineas = [f"📅 *Días disponibles — {titulo_servicio} ({dur_txt})*\n"]
    for idx, d in enumerate(dias, start=1):
        if d["cupos"] > 0:
            sufijo = "horario libre" if d["cupos"] == 1 else "horarios libres"
            lineas.append(f"{idx}. *{d['etiqueta']}* — {d['cupos']} {sufijo}")
        else:
            lineas.append(f"{idx}. *{d['etiqueta']}* — Sin cupo completo")
    lineas.append("\nResponde con el *número* del día para ver las horas (o *0* para volver al menú).")
    return "\n".join(lineas)


def _cargar_sesion(cur, telefono: str, tenant_id: int):
    cur.execute(
        """
        SELECT paso, datos_json
        FROM sesiones_chat
        WHERE telefono = %s AND tenant_id = %s;
        """,
        (telefono, tenant_id),
    )
    row = cur.fetchone()
    if not row:
        return "menu", {}
    datos = row[1] if isinstance(row[1], dict) else json.loads(row[1] or "{}")
    return row[0] or "menu", datos


def _guardar_sesion(cur, telefono: str, tenant_id: int, paso: str, datos: dict):
    cur.execute(
        """
        INSERT INTO sesiones_chat (telefono, tenant_id, paso, datos_json, actualizado_en)
        VALUES (%s, %s, %s, %s::jsonb, CURRENT_TIMESTAMP)
        ON CONFLICT (telefono, tenant_id)
        DO UPDATE SET paso = EXCLUDED.paso,
                      datos_json = EXCLUDED.datos_json,
                      actualizado_en = CURRENT_TIMESTAMP;
        """,
        (telefono, tenant_id, paso, json.dumps(datos, default=str)),
    )


def _listar_servicios(cur, tenant_id: int):
    cur.execute(
        """
        SELECT id, nombre, duracion_min, precio
        FROM servicios
        WHERE COALESCE(tenant_id, business_id) = %s AND COALESCE(activo, TRUE) = TRUE
        ORDER BY id ASC;
        """,
        (tenant_id,),
    )
    return [
        {
            "id": r[0],
            "nombre": r[1],
            "duracion_min": int(r[2] or 30),
            "precio": float(r[3] or 0),
        }
        for r in cur.fetchall()
    ]


def _menu_principal_texto(tenant: dict) -> str:
    if tenant["tipo_nicho"] == "conjunto":
        return (
            f"🏢 *{tenant['nombre']}*\n"
            "¿Qué gestión deseas realizar?\n\n"
            "1. 📅 *Reservar zona común o trasteo*\n"
            "2. 📝 *Radicar PQRS o mantenimiento*\n"
            "3. 🔍 *Consultar estado de mis radicados*\n"
            "4. ❌ *Cancelar mi última reserva activa*\n\n"
            "Escribe el *número* de la opción."
        )
    return (
        f"✂️ *{tenant['nombre']}*\n"
        "¿Qué deseas hacer hoy?\n\n"
        "1. 📅 *Agendar cita* (elige servicio, día y hora)\n"
        "2. 🔍 *Ver mis citas activas*\n"
        "3. ❌ *Cancelar mi última cita activa*\n\n"
        "Escribe el *número* de la opción."
    )


def procesar_mensaje_whatsapp(telefono: str, cuerpo_mensaje: str) -> str:
    texto = (cuerpo_mensaje or "").strip()
    cmd = texto.lower()

    inicializar_esquema_multi()
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                tenant = obtener_tenant_activo(cur)
                tenant_id = tenant["id"]
                paso, datos = _cargar_sesion(cur, telefono, tenant_id)

                if cmd in ("hola", "menu", "menú", "inicio", "0"):
                    _guardar_sesion(cur, telefono, tenant_id, "menu", {})
                    return _menu_principal_texto(tenant)

                if cmd == "cancelar":
                    return _cancelar_ultima_cita(cur, telefono, tenant_id)

                if paso == "menu":
                    if cmd == "1":
                        servicios = _listar_servicios(cur, tenant_id)
                        if not servicios:
                            return "Aún no hay servicios o zonas configurados para este negocio."
                        lineas = ["Elige una opción:\n"]
                        for i, s in enumerate(servicios, start=1):
                            lineas.append(f"{i}. *{s['nombre']}* — {s['duracion_min']} min")
                        lineas.append("\nResponde con el *número* (o *0* para volver).")
                        _guardar_sesion(cur, telefono, tenant_id, "eligiendo_servicio", {"servicios": servicios})
                        return "\n".join(lineas)

                    if cmd == "2" and tenant["tipo_nicho"] == "conjunto":
                        _guardar_sesion(cur, telefono, tenant_id, "esperando_unidad_pqrs", {})
                        return "Indica tu *torre y apartamento* (ej. *Torre 2 - Apto 405*):"

                    if cmd == "2" and tenant["tipo_nicho"] != "conjunto":
                        return _ver_citas_activas(cur, telefono, tenant_id)

                    if cmd == "3" and tenant["tipo_nicho"] == "conjunto":
                        return _ver_pqrs(cur, telefono, tenant_id)

                    if cmd in ("3", "4"):
                        return _cancelar_ultima_cita(cur, telefono, tenant_id)

                    return _menu_principal_texto(tenant)

                if paso == "eligiendo_servicio":
                    servicios = datos.get("servicios") or _listar_servicios(cur, tenant_id)
                    if not cmd.isdigit() or not (1 <= int(cmd) <= len(servicios)):
                        return "Por favor escribe un *número* válido de la lista (o *0* para volver)."
                    elegido = servicios[int(cmd) - 1]
                    dias = obtener_calendario_dias(cur, tenant_id, elegido["duracion_min"], dias_adelante=7)
                    datos_sig = {"servicio": elegido, "dias": dias}
                    _guardar_sesion(cur, telefono, tenant_id, "eligiendo_dia", datos_sig)
                    return formatear_calendario(elegido["nombre"], elegido["duracion_min"], dias)

                if paso == "eligiendo_dia":
                    dias = datos.get("dias") or []
                    servicio = datos.get("servicio")
                    if not cmd.isdigit() or not (1 <= int(cmd) <= len(dias)):
                        return "Escribe el *número* de un día de la lista (o *0* para volver)."
                    dia_sel = dias[int(cmd) - 1]
                    horas = dia_sel.get("horas") or []
                    if not horas:
                        return f"*{dia_sel['etiqueta']}* no tiene cupo completo para *{servicio['nombre']}*. Elige otro número de día."
                    datos["dia_seleccionado"] = dia_sel
                    _guardar_sesion(cur, telefono, tenant_id, "eligiendo_hora", datos)
                    lineas = [f"🕒 *Horas disponibles para {dia_sel['etiqueta']}* ({servicio['nombre']}):\n"]
                    for idx, h in enumerate(horas, start=1):
                        lineas.append(f"{idx}. *{h['hora']}* (hasta {h['hora_fin']})")
                    lineas.append("\nResponde con el *número* de la hora (o *0* para volver).")
                    return "\n".join(lineas)

                if paso == "eligiendo_hora":
                    dia_sel = datos.get("dia_seleccionado") or {}
                    servicio = datos.get("servicio") or {}
                    horas = dia_sel.get("horas") or []
                    if not cmd.isdigit() or not (1 <= int(cmd) <= len(horas)):
                        return "Escribe el *número* de una hora de la lista (o *0* para volver)."

                    hora_sel = horas[int(cmd) - 1]
                    fecha_base = date.fromisoformat(dia_sel["fecha"])
                    hh, mm = map(int, hora_sel["hora"].split(":"))
                    dt_inicio = datetime.combine(fecha_base, time(hh, mm))
                    dur_min = int(servicio.get("duracion_min") or 30)
                    dt_fin = dt_inicio + timedelta(minutes=dur_min)
                    monto = float(servicio.get("precio") or 0)
                    srv_nombre = servicio.get("nombre", "Servicio")
                    fecha_txt = f"{dia_sel.get('etiqueta')} {hora_sel['hora']}"

                    cur.execute(
                        """
                        INSERT INTO citas (
                            tenant_id, cliente, cliente_telefono, servicio, servicio_nombre,
                            precio, fecha, duracion_total_min, hora_inicio, hora_fin,
                            profesional_id, estado, monto, pagado
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'agendada', %s, FALSE)
                        RETURNING id;
                        """,
                        (
                            tenant_id,
                            telefono,
                            telefono,
                            srv_nombre,
                            srv_nombre,
                            monto,
                            fecha_txt,
                            dur_min,
                            dt_inicio,
                            dt_fin,
                            hora_sel.get("profesional_id"),
                            monto,
                        ),
                    )
                    cita_id = cur.fetchone()[0]
                    _guardar_sesion(cur, telefono, tenant_id, "menu", {})

                    return (
                        f"✅ *¡Reserva/cita #{cita_id} confirmada!*\n"
                        f"• *Detalle:* {srv_nombre} ({dur_min} min)\n"
                        f"• *Fecha:* {dia_sel.get('etiqueta')}\n"
                        f"• *Horario:* {hora_sel['hora']} - {hora_sel['hora_fin']}\n"
                        f"• *Estado:* Agendada\n\n"
                        "Escribe *CANCELAR* si necesitas liberar este turno o *MENU* para ver más opciones."
                    )

                if paso == "esperando_unidad_pqrs":
                    datos["unidad"] = texto
                    _guardar_sesion(cur, telefono, tenant_id, "esperando_desc_pqrs", datos)
                    return "Describe brevemente la solicitud o novedad de mantenimiento:"

                if paso == "esperando_desc_pqrs":
                    unidad = datos.get("unidad", "Sin unidad")
                    cur.execute(
                        """
                        INSERT INTO pqrs_casos (tenant_id, telefono, unidad, descripcion, estado)
                        VALUES (%s, %s, %s, %s, 'abierto')
                        RETURNING id;
                        """,
                        (tenant_id, telefono, unidad, texto),
                    )
                    radicado_id = cur.fetchone()[0]
                    _guardar_sesion(cur, telefono, tenant_id, "menu", {})
                    return (
                        f"✅ *PQRS radicada con éxito*\n"
                        f"• *Radicado:* PQRS-{radicado_id}\n"
                        f"• *Unidad:* {unidad}\n"
                        f"• *Estado:* Abierto"
                    )

                _guardar_sesion(cur, telefono, tenant_id, "menu", {})
                return _menu_principal_texto(tenant)
    finally:
        conn.close()


def _ver_citas_activas(cur, telefono: str, tenant_id: int) -> str:
    cur.execute(
        """
        SELECT id, COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, estado
        FROM citas
        WHERE COALESCE(tenant_id, business_id) = %s
          AND COALESCE(cliente_telefono, cliente) = %s
          AND estado NOT IN ('cancelada', 'no_asistio')
        ORDER BY hora_inicio ASC NULLS LAST, id DESC
        LIMIT 5;
        """,
        (tenant_id, telefono),
    )
    rows = cur.fetchall()
    if not rows:
        return "No tienes reservas o citas activas en este momento. Escribe *1* para agendar."
    lineas = ["📌 *Tus citas / reservas activas:*\n"]
    for cid, serv, h_ini, h_fin, est in rows:
        fin_str = h_fin.strftime("%H:%M") if h_fin else ""
        ini_str = h_ini.strftime("%Y-%m-%d %H:%M") if h_ini else ""
        lineas.append(f"• *#{cid}* {serv} — {ini_str}{' - ' + fin_str if fin_str else ''} ({est})")
    return "\n".join(lineas)


def _ver_pqrs(cur, telefono: str, tenant_id: int) -> str:
    cur.execute(
        """
        SELECT id, unidad, descripcion, estado
        FROM pqrs_casos
        WHERE tenant_id = %s AND telefono = %s
        ORDER BY id DESC
        LIMIT 5;
        """,
        (tenant_id, telefono),
    )
    rows = cur.fetchall()
    if not rows:
        return "No tienes radicados PQRS registrados aún. Escribe *MENU* para volver."
    lineas = ["📋 *Tus radicados recientes:*\n"]
    for pid, uni, desc, est in rows:
        lineas.append(f"• *PQRS-{pid}* ({uni}) — Estado: *{est}* | {desc[:45]}")
    return "\n".join(lineas)


def _cancelar_ultima_cita(cur, telefono: str, tenant_id: int) -> str:
    cur.execute(
        """
        SELECT id, COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin
        FROM citas
        WHERE COALESCE(tenant_id, business_id) = %s
          AND COALESCE(cliente_telefono, cliente) = %s
          AND estado NOT IN ('cancelada', 'no_asistio')
        ORDER BY hora_inicio DESC NULLS LAST, id DESC
        LIMIT 1;
        """,
        (tenant_id, telefono),
    )
    row = cur.fetchone()
    if not row:
        return "No encontré una cita o reserva activa para cancelar. Escribe *MENU* para volver."

    cita_id, serv, h_ini, h_fin = row
    cur.execute(
        """
        UPDATE citas
        SET estado = 'cancelada',
            alerta_cancelacion = TRUE,
            reflejado_en_chat = TRUE
        WHERE id = %s AND COALESCE(tenant_id, business_id) = %s;
        """,
        (cita_id, tenant_id),
    )
    _guardar_sesion(cur, telefono, tenant_id, "menu", {})
    rango_txt = (h_ini.strftime("%Y-%m-%d %H:%M") if h_ini else "") + (f" - {h_fin.strftime('%H:%M')}" if h_fin else "")
    return (
        f"❌ *Cita / reserva #{cita_id} cancelada*\n"
        f"El turno de *{serv}* ({rango_txt}) fue cancelado y liberado en el calendario y en el panel."
    )


def actualizar_estado_cita_crm(tenant_id: int, cita_id: int, accion: str):
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                if accion == "pagar":
                    cur.execute(
                        """
                        UPDATE citas
                        SET pagado = TRUE, estado = 'completada'
                        WHERE id = %s AND COALESCE(tenant_id, business_id) = %s;
                        """,
                        (cita_id, tenant_id),
                    )
                elif accion == "cancelar":
                    cur.execute(
                        """
                        UPDATE citas
                        SET estado = 'cancelada',
                            alerta_cancelacion = TRUE,
                            reflejado_en_chat = TRUE
                        WHERE id = %s AND COALESCE(tenant_id, business_id) = %s;
                        """,
                        (cita_id, tenant_id),
                    )
                elif accion == "limpiar_alertas":
                    cur.execute(
                        """
                        UPDATE citas
                        SET alerta_cancelacion = FALSE
                        WHERE COALESCE(tenant_id, business_id) = %s;
                        """,
                        (tenant_id,),
                    )
    finally:
        conn.close()


def obtener_pqrs_panel(tenant_id: int):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, telefono, unidad, descripcion, estado, creado_en
                FROM pqrs_casos
                WHERE tenant_id = %s
                ORDER BY id DESC
                LIMIT 15;
                """,
                (tenant_id,),
            )
            return [
                {
                    "id": r[0],
                    "telefono": r[1],
                    "unidad": r[2],
                    "descripcion": r[3],
                    "estado": r[4],
                    "fecha": r[5].strftime("%Y-%m-%d %H:%M") if r[5] else "",
                }
                for r in cur.fetchall()
            ]
    finally:
        conn.close()


def obtener_analitica_bi(tenant_id: int):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    TO_CHAR(gs.dia, 'DD Mon') AS etiqueta,
                    COUNT(c.id) AS total_citas,
                    COALESCE(SUM(CASE WHEN c.pagado = TRUE OR c.estado = 'completada' THEN COALESCE(c.monto, c.precio, 0) ELSE 0 END), 0) AS ingresos
                FROM generate_series(CURRENT_DATE - INTERVAL '13 days', CURRENT_DATE, INTERVAL '1 day') AS gs(dia)
                LEFT JOIN citas c
                    ON COALESCE(c.tenant_id, c.business_id) = %s
                   AND DATE(c.hora_inicio) = DATE(gs.dia)
                   AND c.estado NOT IN ('cancelada', 'no_asistio')
                GROUP BY gs.dia
                ORDER BY gs.dia ASC;
                """,
                (tenant_id,),
            )
            filas_dias = cur.fetchall()
            dias_labels = [r[0] for r in filas_dias]
            dias_citas = [int(r[1]) for r in filas_dias]
            dias_ingresos = [float(r[2]) for r in filas_dias]

            cur.execute(
                """
                SELECT
                    TO_CHAR(gs.mes, 'Mon YYYY') AS etiqueta,
                    COUNT(c.id) AS total_citas,
                    COALESCE(SUM(CASE WHEN c.pagado = TRUE OR c.estado = 'completada' THEN COALESCE(c.monto, c.precio, 0) ELSE 0 END), 0) AS ingresos
                FROM generate_series(
                    DATE_TRUNC('month', CURRENT_DATE) - INTERVAL '5 months',
                    DATE_TRUNC('month', CURRENT_DATE),
                    INTERVAL '1 month'
                ) AS gs(mes)
                LEFT JOIN citas c
                    ON COALESCE(c.tenant_id, c.business_id) = %s
                   AND DATE_TRUNC('month', c.hora_inicio) = gs.mes
                   AND c.estado NOT IN ('cancelada', 'no_asistio')
                GROUP BY gs.mes
                ORDER BY gs.mes ASC;
                """,
                (tenant_id,),
            )
            filas_meses = cur.fetchall()
            meses_labels = [r[0] for r in filas_meses]
            meses_citas = [int(r[1]) for r in filas_meses]
            meses_ingresos = [float(r[2]) for r in filas_meses]

            var_citas_pct = 0.0
            var_ingresos_pct = 0.0
            if len(meses_citas) >= 2:
                prev_c, curr_c = meses_citas[-2], meses_citas[-1]
                if prev_c > 0:
                    var_citas_pct = round(((curr_c - prev_c) / prev_c) * 100, 1)
                elif curr_c > 0:
                    var_citas_pct = 100.0

                prev_i, curr_i = meses_ingresos[-2], meses_ingresos[-1]
                if prev_i > 0:
                    var_ingresos_pct = round(((curr_i - prev_i) / prev_i) * 100, 1)
                elif curr_i > 0:
                    var_ingresos_pct = 100.0

            return {
                "dias_labels": dias_labels,
                "dias_citas": dias_citas,
                "dias_ingresos": dias_ingresos,
                "meses_labels": meses_labels,
                "meses_citas": meses_citas,
                "meses_ingresos": meses_ingresos,
                "var_citas_pct": var_citas_pct,
                "var_ingresos_pct": var_ingresos_pct,
            }
    finally:
        conn.close()


def obtener_datos_panel(tenant_id: int):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nombre, tipo_nicho, demo_activo FROM tenants ORDER BY id ASC;")
            tenants = [
                {"id": r[0], "nombre": r[1], "tipo_nicho": r[2], "demo_activo": bool(r[3])}
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN DATE(hora_inicio) = CURRENT_DATE AND estado != 'cancelada' AND (pagado = TRUE OR estado = 'completada') THEN COALESCE(monto, precio, 0) ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN DATE(hora_inicio) = CURRENT_DATE AND estado != 'cancelada' AND pagado = FALSE AND estado != 'completada' THEN COALESCE(monto, precio, 0) ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN estado != 'cancelada' AND (pagado = TRUE OR estado = 'completada') THEN COALESCE(monto, precio, 0) ELSE 0 END), 0)
                FROM citas
                WHERE COALESCE(tenant_id, business_id) = %s;
                """,
                (tenant_id,),
            )
            fin = cur.fetchone() or (0, 0, 0)

            cur.execute(
                """
                SELECT id, COALESCE(cliente_telefono, cliente), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, duracion_total_min, estado, reflejado_en_chat
                FROM citas
                WHERE COALESCE(tenant_id, business_id) = %s AND estado = 'cancelada' AND alerta_cancelacion = TRUE
                ORDER BY id DESC
                LIMIT 10;
                """,
                (tenant_id,),
            )
            alertas = [
                {
                    "id": r[0],
                    "telefono": r[1],
                    "servicio": r[2],
                    "inicio": r[3].strftime("%Y-%m-%d %H:%M") if r[3] else "",
                    "fin": r[4].strftime("%H:%M") if r[4] else "",
                    "duracion": r[5] or 30,
                    "estado": r[6],
                    "en_chat": bool(r[7]),
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT id, COALESCE(cliente_telefono, cliente), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, duracion_total_min, estado, COALESCE(monto, precio, 0), (pagado OR estado = 'completada')
                FROM citas
                WHERE COALESCE(tenant_id, business_id) = %s
                ORDER BY hora_inicio DESC NULLS LAST, id DESC
                LIMIT 20;
                """,
                (tenant_id,),
            )
            citas = [
                {
                    "id": r[0],
                    "telefono": r[1],
                    "servicio": r[2],
                    "inicio": r[3].strftime("%Y-%m-%d %H:%M") if r[3] else "",
                    "fin": r[4].strftime("%H:%M") if r[4] else "",
                    "duracion": r[5] or 30,
                    "estado": r[6],
                    "monto": float(r[7] or 0),
                    "pagado": bool(r[8]),
                }
                for r in cur.fetchall()
            ]

            return {
                "tenants": tenants,
                "cobrado_hoy": float(fin[0] or 0),
                "por_cobrar_hoy": float(fin[1] or 0),
                "total_acumulado": float(fin[2] or 0),
                "alertas_cancelacion": alertas,
                "citas": citas,
            }
    finally:
        conn.close()


@multi_bp.route("/admin/cambiar-demo", methods=["POST"])
def ruta_cambiar_demo():
    tenant_id_elegido = request.form.get("tenant_id")
    if tenant_id_elegido:
        cambiar_tenant_demo(int(tenant_id_elegido))
    return redirect("/panel-demo")


@multi_bp.route("/admin/cita-accion", methods=["POST"])
def ruta_cita_accion():
    tenant_id = int(request.form.get("tenant_id", 0))
    cita_id = int(request.form.get("cita_id", 0))
    accion = request.form.get("accion", "")
    if tenant_id and accion:
        actualizar_estado_cita_crm(tenant_id, cita_id, accion)
    return redirect("/panel-demo")


@multi_bp.route("/panel-demo")
def ruta_panel_demo():
    inicializar_esquema_multi()
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            tenant = obtener_tenant_activo(cur)
    finally:
        conn.close()

    datos = obtener_datos_panel(tenant["id"])
    bi = obtener_analitica_bi(tenant["id"])
    pqrs_lista = obtener_pqrs_panel(tenant["id"]) if tenant["tipo_nicho"] == "conjunto" else []

    html = """
    <!doctype html>
    <html lang="es">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>CRM Operativo · {{ tenant.nombre }}</title>
      <script src="https://cdn.tailwindcss.com"></script>
      <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    </head>
    <body class="bg-slate-100 text-slate-800 antialiased">
      <header class="bg-slate-900 text-white shadow-lg">
        <div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <span class="text-xs uppercase tracking-wider text-emerald-400 font-semibold">Plataforma de Automatización</span>
            <h1 class="text-xl font-bold flex items-center gap-2">
              {{ tenant.nombre }}
              <span class="text-xs px-2.5 py-0.5 rounded-full bg-slate-800 border border-slate-700 text-slate-300">
                {{ "Conjunto Residencial" if tenant.tipo_nicho == "conjunto" else "Salón & Agenda" }}
              </span>
            </h1>
          </div>

          <form action="/admin/cambiar-demo" method="POST" class="flex items-center gap-2">
            <select name="tenant_id" class="bg-slate-800 text-white text-sm rounded-lg px-3 py-2 border border-slate-700">
              {% for t in datos.tenants %}
                <option value="{{ t.id }}" {% if t.id == tenant.id %}selected{% endif %}>
                  {{ t.nombre }} ({{ t.tipo_nicho }})
                </option>
              {% endfor %}
            </select>
            <button type="submit" class="bg-emerald-500 hover:bg-emerald-600 text-slate-950 font-semibold text-sm px-4 py-2 rounded-lg">
              Cambiar Demo
            </button>
          </form>
        </div>
      </header>

      <main class="max-w-5xl mx-auto px-4 py-6 space-y-6">
        <section class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200">
            <p class="text-xs font-medium text-slate-500 uppercase">Cobrado Hoy</p>
            <p class="text-2xl font-extrabold text-emerald-600 mt-1">${{ "{:,.0f}".format(datos.cobrado_hoy) }}</p>
            <p class="text-xs text-slate-400 mt-1">Ingresos confirmados del día</p>
          </div>
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200">
            <p class="text-xs font-medium text-slate-500 uppercase">Por Cobrar Hoy</p>
            <p class="text-2xl font-extrabold text-amber-500 mt-1">${{ "{:,.0f}".format(datos.por_cobrar_hoy) }}</p>
            <p class="text-xs text-slate-400 mt-1">Turnos agendados pendientes</p>
          </div>
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200">
            <p class="text-xs font-medium text-slate-500 uppercase">Total Acumulado</p>
            <p class="text-2xl font-extrabold text-blue-600 mt-1">${{ "{:,.0f}".format(datos.total_acumulado) }}</p>
            <p class="text-xs text-slate-400 mt-1">Histórico pagado en sistema</p>
          </div>
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200">
            <p class="text-xs font-medium text-slate-500 uppercase">Alertas Cancelación</p>
            <p class="text-2xl font-extrabold {% if datos.alertas_cancelacion %}text-rose-600{% else %}text-slate-700{% endif %} mt-1">
              {{ datos.alertas_cancelacion|length }}
            </p>
            <p class="text-xs text-slate-400 mt-1">Cupos liberados recientes</p>
          </div>
        </section>

        <section class="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200">
            <div class="flex items-center justify-between mb-3">
              <div>
                <h2 class="font-bold text-slate-800 text-sm">📊 Comportamiento Diario (14 días)</h2>
                <p class="text-xs text-slate-400">Citas/reservas vs. ingresos cobrados</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full font-semibold {{ 'bg-emerald-100 text-emerald-700' if bi.var_citas_pct >= 0 else 'bg-rose-100 text-rose-700' }}">
                {{ '▲ +' if bi.var_citas_pct >= 0 else '▼ ' }}{{ bi.var_citas_pct }}% citas mes
              </span>
            </div>
            <div class="h-56"><canvas id="chartDias"></canvas></div>
          </div>

          <div class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200">
            <div class="flex items-center justify-between mb-3">
              <div>
                <h2 class="font-bold text-slate-800 text-sm">📈 Tendencia Mensual (6 meses)</h2>
                <p class="text-xs text-slate-400">Aumento o caída mensual</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full font-semibold {{ 'bg-emerald-100 text-emerald-700' if bi.var_ingresos_pct >= 0 else 'bg-rose-100 text-rose-700' }}">
                {{ '▲ +' if bi.var_ingresos_pct >= 0 else '▼ ' }}{{ bi.var_ingresos_pct }}% ingresos mes
              </span>
            </div>
            <div class="h-56"><canvas id="chartMeses"></canvas></div>
          </div>
        </section>

        {% if datos.alertas_cancelacion %}
        <section class="bg-rose-50 border border-rose-200 rounded-2xl p-4 shadow-sm">
          <div class="flex items-center justify-between mb-3">
            <h2 class="text-sm font-bold text-rose-800">🔔 Alertas de cancelación recientes</h2>
            <form action="/admin/cita-accion" method="POST">
              <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
              <input type="hidden" name="cita_id" value="0">
              <input type="hidden" name="accion" value="limpiar_alertas">
              <button type="submit" class="text-xs bg-rose-600 text-white px-3 py-1 rounded-lg font-medium">Marcar vistas</button>
            </form>
          </div>
          <div class="space-y-2">
            {% for a in datos.alertas_cancelacion %}
            <div class="bg-white/80 rounded-xl px-3 py-2 flex flex-wrap items-center justify-between text-xs border border-rose-100">
              <div>
                <span class="font-bold text-rose-700">#{{ a.id }}</span> ·
                <span class="font-semibold">{{ a.servicio }}</span> ({{ a.duracion }} min) ·
                <span class="text-slate-600">{{ a.inicio }}</span>
              </div>
              <span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 font-medium">
                {{ "Sincronizado en chat" if a.en_chat else "Pendiente chat" }}
              </span>
            </div>
            {% endfor %}
          </div>
        </section>
        {% endif %}

        <section class="bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden">
          <div class="px-5 py-4 border-b border-slate-100 flex items-center justify-between">
            <h2 class="font-bold text-slate-800">
              {{ "📅 Reservas de Zonas Comunes y Trasteos" if tenant.tipo_nicho == "conjunto" else "📅 Agenda y Control de Turnos" }}
            </h2>
          </div>
          <div class="divide-y divide-slate-100">
            {% for c in datos.citas %}
            <div class="p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 hover:bg-slate-50">
              <div class="space-y-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-xs font-bold text-slate-400">#{{ c.id }}</span>
                  <span class="font-bold text-slate-900">{{ c.servicio }}</span>
                  <span class="text-xs px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 font-semibold">{{ c.duracion }} min</span>
                  {% if c.estado == 'cancelada' %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-rose-100 text-rose-700 font-semibold">Cancelada</span>
                  {% elif c.pagado %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 font-semibold">Pagado</span>
                  {% else %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-700 font-semibold">Por cobrar</span>
                  {% endif %}
                </div>
                <p class="text-xs text-slate-500">🕒 {{ c.inicio }}{% if c.fin %} - {{ c.fin }}{% endif %} · 📱 {{ c.telefono }} · 💵 ${{ "{:,.0f}".format(c.monto) }}</p>
              </div>
              {% if c.estado != 'cancelada' %}
              <div class="flex items-center gap-2">
                {% if not c.pagado %}
                <form action="/admin/cita-accion" method="POST">
                  <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                  <input type="hidden" name="cita_id" value="{{ c.id }}">
                  <input type="hidden" name="accion" value="pagar">
                  <button type="submit" class="text-xs bg-emerald-600 text-white px-3 py-1.5 rounded-lg font-medium">Cobrar</button>
                </form>
                {% endif %}
                <form action="/admin/cita-accion" method="POST">
                  <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                  <input type="hidden" name="cita_id" value="{{ c.id }}">
                  <input type="hidden" name="accion" value="cancelar">
                  <button type="submit" class="text-xs bg-slate-200 hover:bg-rose-600 hover:text-white text-slate-700 px-3 py-1.5 rounded-lg font-medium">Cancelar</button>
                </form>
              </div>
              {% endif %}
            </div>
            {% else %}
            <div class="p-8 text-center text-sm text-slate-400">Aún no hay registros. Escribe "Hola" al bot para probar.</div>
            {% endfor %}
          </div>
        </section>

        {% if tenant.tipo_nicho == "conjunto" %}
        <section class="bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden">
          <div class="px-5 py-4 border-b border-slate-100">
            <h2 class="font-bold text-slate-800">📝 Bandeja de PQRS y Mantenimiento</h2>
          </div>
          <div class="divide-y divide-slate-100">
            {% for p in pqrs_lista %}
            <div class="p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div>
                <span class="text-xs font-bold text-blue-600">PQRS-{{ p.id }}</span> ·
                <span class="text-xs font-semibold text-slate-700">{{ p.unidad }}</span>
                <p class="text-sm text-slate-700 mt-0.5">{{ p.descripcion }}</p>
                <p class="text-xs text-slate-400 mt-0.5">{{ p.fecha }} · {{ p.telefono }}</p>
              </div>
              <span class="self-start sm:self-center text-xs px-2.5 py-1 rounded-full bg-blue-50 text-blue-700 font-semibold uppercase">{{ p.estado }}</span>
            </div>
            {% else %}
            <div class="p-6 text-center text-sm text-slate-400">No hay PQRS radicadas todavía.</div>
            {% endfor %}
          </div>
        </section>
        {% endif %}
      </main>

      <script>
        const biData = {{ bi | tojson }};
        new Chart(document.getElementById('chartDias'), {
          data: {
            labels: biData.dias_labels,
            datasets: [
              { type: 'bar', label: 'Ingresos ($)', data: biData.dias_ingresos, backgroundColor: 'rgba(16, 185, 129, 0.75)', borderRadius: 6, yAxisID: 'yIngresos' },
              { type: 'line', label: 'Citas / Reservas', data: biData.dias_citas, borderColor: '#1e293b', backgroundColor: '#1e293b', tension: 0.35, borderWidth: 2, yAxisID: 'yCitas' }
            ]
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              yIngresos: { type: 'linear', position: 'left', beginAtZero: true },
              yCitas: { type: 'linear', position: 'right', beginAtZero: true, grid: { drawOnChartArea: false }, ticks: { stepSize: 1 } }
            }
          }
        });

        new Chart(document.getElementById('chartMeses'), {
          type: 'line',
          data: {
            labels: biData.meses_labels,
            datasets: [
              { label: 'Ingresos Mensuales ($)', data: biData.meses_ingresos, borderColor: '#2563eb', backgroundColor: 'rgba(37, 99, 235, 0.14)', fill: true, tension: 0.35 },
              { label: 'Total Citas / Reservas', data: biData.meses_citas, borderColor: '#f59e0b', backgroundColor: '#f59e0b', tension: 0.35 }
            ]
          },
          options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } }
        });
      </script>
    </body>
    </html>
    """
    return render_template_string(html, tenant=tenant, datos=datos, bi=bi, pqrs_lista=pqrs_lista)


@multi_bp.route("/whatsapp/demo", methods=["POST"])
def ruta_whatsapp_demo():
    telefono = request.form.get("From", "")
    cuerpo = request.form.get("Body", "")
    respuesta = procesar_mensaje_whatsapp(telefono, cuerpo)
    resp = MessagingResponse()
    resp.message(respuesta)
    return str(resp), 200
