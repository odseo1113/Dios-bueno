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


def _sync_secuencia_tenants(cur):
    cur.execute("""
        SELECT setval(
            pg_get_serial_sequence('tenants', 'id'),
            COALESCE((SELECT MAX(id) FROM tenants), 0) + 1,
            false
        );
    """)


def _parsear_hora(valor, por_defecto: time) -> time:
    if isinstance(valor, time):
        return valor
    if isinstance(valor, str) and valor.strip():
        partes = valor.strip().split(":")
        try:
            hh = int(partes[0])
            mm = int(partes[1]) if len(partes) > 1 else 0
            return time(hh, mm)
        except (ValueError, IndexError):
            return por_defecto
    return por_defecto


def _condicion_cuenta(cur, tabla: str, alias: str = "") -> str:
    pref = f"{alias}." if alias else ""
    cols = _cols_tabla(cur, tabla)
    if "tenant_id" in cols and "business_id" in cols:
        return f"({pref}tenant_id = %s OR {pref}business_id = %s)"
    if "tenant_id" in cols:
        return f"{pref}tenant_id = %s"
    if "business_id" in cols:
        return f"{pref}business_id = %s"
    return "TRUE"


def _params_cuenta(cur, tabla: str, tenant_id: int) -> tuple:
    cols = _cols_tabla(cur, tabla)
    if "tenant_id" in cols and "business_id" in cols:
        return (tenant_id, tenant_id)
    if "tenant_id" in cols or "business_id" in cols:
        return (tenant_id,)
    return ()


def _resolver_business_id_valido(cur, cols_citas: set, tenant_id: int):
    if "business_id" not in cols_citas:
        return None
    if not _cols_tabla(cur, "businesses"):
        return None
    cur.execute("SELECT 1 FROM businesses WHERE id = %s;", (tenant_id,))
    if cur.fetchone():
        return tenant_id
    return None


def inicializar_esquema_multi():
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS tenants (
                        id SERIAL PRIMARY KEY,
                        nombre TEXT NOT NULL,
                        tipo_nicho VARCHAR(40) NOT NULL DEFAULT 'general',
                        demo_activo BOOLEAN NOT NULL DEFAULT FALSE,
                        creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS demo_activo BOOLEAN NOT NULL DEFAULT FALSE;")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS tipo_nicho VARCHAR(40) NOT NULL DEFAULT 'general';")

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
                        especialidad VARCHAR(120) DEFAULT 'Atención General',
                        hora_apertura TIME NOT NULL DEFAULT '08:00:00',
                        hora_cierre TIME NOT NULL DEFAULT '19:00:00',
                        paso_min INTEGER NOT NULL DEFAULT 30,
                        activo BOOLEAN NOT NULL DEFAULT TRUE
                    );
                """)
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS hora_apertura TIME NOT NULL DEFAULT '08:00:00';")
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS hora_cierre TIME NOT NULL DEFAULT '19:00:00';")
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS paso_min INTEGER NOT NULL DEFAULT 30;")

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
                cols_biz = _cols_tabla(cur, "businesses")
                if "business_id" in cols_citas:
                    cur.execute("UPDATE citas SET tenant_id = business_id WHERE tenant_id IS NULL AND business_id IS NOT NULL;")
                    if cols_biz:
                        cur.execute("""
                            UPDATE citas c
                            SET business_id = c.tenant_id
                            WHERE c.business_id IS NULL
                              AND c.tenant_id IS NOT NULL
                              AND EXISTS (SELECT 1 FROM businesses b WHERE b.id = c.tenant_id);
                        """)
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
                        unidad VARCHAR(80) DEFAULT 'General',
                        descripcion TEXT NOT NULL,
                        estado VARCHAR(30) NOT NULL DEFAULT 'abierto',
                        creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                """)

                if cols_biz:
                    expr_nombre = "COALESCE(NULLIF(name, ''), 'Cuenta ' || id)"
                    if "name" in cols_biz and "nombre" in cols_biz:
                        expr_nombre = "COALESCE(NULLIF(name, ''), NULLIF(nombre, ''), 'Cuenta ' || id)"
                    elif "nombre" in cols_biz:
                        expr_nombre = "COALESCE(NULLIF(nombre, ''), 'Cuenta ' || id)"

                    cur.execute(f"""
                        INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo)
                        SELECT
                            id,
                            {expr_nombre},
                            'general',
                            FALSE
                        FROM businesses
                        ON CONFLICT (id) DO NOTHING;
                    """)

                _sync_secuencia_tenants(cur)

                cur.execute("""
                    INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo)
                    SELECT
                        COALESCE((SELECT MAX(id) FROM tenants), 0) + 1,
                        'Cuenta Demo General',
                        'general',
                        FALSE
                    WHERE NOT EXISTS (SELECT 1 FROM tenants);
                """)

                _sync_secuencia_tenants(cur)

                cur.execute("SELECT COUNT(*) FROM tenants WHERE demo_activo = TRUE;")
                if cur.fetchone()[0] == 0:
                    cur.execute("""
                        UPDATE tenants SET demo_activo = TRUE
                        WHERE id = (SELECT id FROM tenants ORDER BY id ASC LIMIT 1);
                    """)

                cur.execute("SELECT id, nombre, tipo_nicho FROM tenants;")
                for tid, tnombre, tnicho in cur.fetchall():
                    nicho_txt = (tnicho or "").lower()
                    nom_txt = (tnombre or "").lower()
                    es_salon_o_canina = (
                        "salon" in nicho_txt or "salón" in nicho_txt or "peluquer" in nicho_txt or "canin" in nicho_txt
                        or "salon" in nom_txt or "salón" in nom_txt or "peluquer" in nom_txt or "canin" in nom_txt
                    )

                    cur.execute("SELECT COUNT(*) FROM profesionales WHERE tenant_id = %s;", (tid,))
                    if cur.fetchone()[0] == 0:
                        if es_salon_o_canina:
                            cur.execute(
                                """
                                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, activo)
                                VALUES (%s, %s, %s, '09:00:00', '20:30:00', 30, TRUE);
                                """,
                                (tid, f"Estilista / Especialista {tnombre}", "Peluquería y Estética"),
                            )
                        else:
                            cur.execute(
                                """
                                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, activo)
                                VALUES (%s, %s, %s, '08:00:00', '19:00:00', 30, TRUE);
                                """,
                                (tid, f"Atención {tnombre}", "General"),
                            )

                    cond_srv = _condicion_cuenta(cur, "servicios")
                    cur.execute(f"SELECT COUNT(*) FROM servicios WHERE {cond_srv};", _params_cuenta(cur, "servicios", tid))
                    if cur.fetchone()[0] == 0:
                        if "canin" in nicho_txt or "canin" in nom_txt:
                            items_base = [
                                ("Baño y Secado Canino", 45, 35000),
                                ("Corte y Estética Canina", 60, 50000),
                                ("Profilaxis / Cuidado Especial", 40, 40000),
                            ]
                        elif "salon" in nicho_txt or "salón" in nicho_txt or "peluquer" in nicho_txt or "salon" in nom_txt or "salón" in nom_txt or "peluquer" in nom_txt:
                            items_base = [
                                ("Corte y Peinado", 40, 30000),
                                ("Coloración / Tratamiento Capilar", 90, 85000),
                                ("Manicure y Pedicure", 60, 45000),
                            ]
                        else:
                            items_base = [
                                ("Atención / Consulta Estándar", 30, 0),
                                ("Sesión / Valoración Extendida", 60, 0),
                                ("Reserva de Espacio / Trámite", 90, 0),
                            ]
                        for i_nom, i_dur, i_pre in items_base:
                            cur.execute(
                                """
                                INSERT INTO servicios (tenant_id, nombre, duracion_min, precio, activo)
                                VALUES (%s, %s, %s, %s, TRUE);
                                """,
                                (tid, i_nom, i_dur, i_pre),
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
        return {"id": row[0], "nombre": row[1], "tipo_nicho": (row[2] or "general").lower()}

    cur.execute("SELECT id, nombre, tipo_nicho FROM tenants ORDER BY id ASC LIMIT 1;")
    fallback = cur.fetchone()
    if fallback:
        return {"id": fallback[0], "nombre": fallback[1], "tipo_nicho": (fallback[2] or "general").lower()}

    return {"id": 1, "nombre": "Cuenta Demo General", "tipo_nicho": "general"}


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
    finally:
        conn.close()


def obtener_horas_disponibles(
    cur,
    tenant_id: int,
    fecha_obj: date,
    duracion_min: int,
    apertura_defecto: time = time(8, 0),
    cierre_defecto: time = time(19, 0),
    paso_defecto: int = 30,
):
    duracion = timedelta(minutes=max(15, int(duracion_min or 30)))

    cur.execute(
        """
        SELECT id, nombre, hora_apertura, hora_cierre, paso_min
        FROM profesionales
        WHERE tenant_id = %s AND activo = TRUE
        ORDER BY id ASC;
        """,
        (tenant_id,),
    )
    rows_prof = cur.fetchall()

    profesionales_cfg = []
    if rows_prof:
        for pid, pnom, h_ap, h_ci, paso_p in rows_prof:
            ap = _parsear_hora(h_ap, apertura_defecto)
            ci = _parsear_hora(h_ci, cierre_defecto)
            paso = timedelta(minutes=max(15, int(paso_p or paso_defecto or 30)))
            if ci > ap:
                profesionales_cfg.append({
                    "id": pid,
                    "nombre": pnom,
                    "apertura": ap,
                    "cierre": ci,
                    "paso": paso,
                })

    if not profesionales_cfg:
        profesionales_cfg.append({
            "id": None,
            "nombre": "Atención General",
            "apertura": apertura_defecto,
            "cierre": cierre_defecto,
            "paso": timedelta(minutes=max(15, int(paso_defecto or 30))),
        })

    ids_prof_validos = [p["id"] for p in profesionales_cfg if p["id"] is not None]
    cond_citas = _condicion_cuenta(cur, "citas")

    cur.execute(
        f"""
        SELECT profesional_id,
               hora_inicio,
               COALESCE(hora_fin, hora_inicio + (COALESCE(duracion_total_min, 30) * INTERVAL '1 minute')) AS hora_fin
        FROM citas
        WHERE {cond_citas}
          AND hora_inicio IS NOT NULL
          AND DATE(hora_inicio) = %s
          AND estado NOT IN ('cancelada', 'no_asistio');
        """,
        _params_cuenta(cur, "citas", tenant_id) + (fecha_obj,),
    )

    ocupadas_por_prof = {pid: [] for pid in ids_prof_validos}
    ocupadas_sin_prof = []

    for prof_id, h_ini, h_fin in cur.fetchall():
        if prof_id is not None and prof_id in ocupadas_por_prof:
            ocupadas_por_prof[prof_id].append((h_ini, h_fin))
        else:
            ocupadas_sin_prof.append((h_ini, h_fin))

    slots_por_hora = {}

    for prof in profesionales_cfg:
        pid = prof["id"]
        inicio_jornada = datetime.combine(fecha_obj, prof["apertura"])
        fin_jornada = datetime.combine(fecha_obj, prof["cierre"])
        paso = prof["paso"]

        candidato = inicio_jornada
        while candidato + duracion <= fin_jornada:
            fin_candidato = candidato + duracion

            if ocupadas_sin_prof and any(
                candidato < f and fin_candidato > i for i, f in ocupadas_sin_prof
            ):
                candidato += paso
                continue

            if pid is not None:
                cruce = any(
                    candidato < f and fin_candidato > i
                    for i, f in ocupadas_por_prof[pid]
                )
            else:
                cruce = False

            if not cruce:
                clave_hora = candidato.strftime("%H:%M")
                if clave_hora not in slots_por_hora:
                    slots_por_hora[clave_hora] = {
                        "hora": clave_hora,
                        "hora_fin": fin_candidato.strftime("%H:%M"),
                        "dt_inicio": candidato,
                        "dt_fin": fin_candidato,
                        "profesional_id": pid,
                        "profesional_nombre": prof["nombre"],
                    }

            candidato += paso

    return [slots_por_hora[k] for k in sorted(slots_por_hora.keys())]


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


def _formatear_duracion(duracion_min: int) -> str:
    if duracion_min >= 60 and duracion_min % 60 == 0:
        return f"{duracion_min // 60} h"
    if duracion_min > 60:
        return f"{duracion_min // 60} h {duracion_min % 60} min"
    return f"{duracion_min} min"


def formatear_calendario(titulo_servicio: str, duracion_min: int, dias: list) -> str:
    dur_txt = _formatear_duracion(duracion_min)
    lineas = [f"📅 *Disponibilidad — {titulo_servicio} ({dur_txt})*\n"]
    for idx, d in enumerate(dias, start=1):
        if d["cupos"] > 0:
            sufijo = "cupo libre" if d["cupos"] == 1 else "cupos libres"
            lineas.append(f"{idx}. *{d['etiqueta']}* — {d['cupos']} {sufijo}")
        else:
            lineas.append(f"{idx}. *{d['etiqueta']}* — Sin cupo disponible")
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
    cond_srv = _condicion_cuenta(cur, "servicios")
    cur.execute(
        f"""
        SELECT id, nombre, duracion_min, precio
        FROM servicios
        WHERE {cond_srv} AND COALESCE(activo, TRUE) = TRUE
        ORDER BY id ASC;
        """,
        _params_cuenta(cur, "servicios", tenant_id),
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
    nicho = (tenant.get("tipo_nicho") or "").lower()
    nombre = (tenant.get("nombre") or "").lower()
    if "canin" in nicho or "canin" in nombre:
        subtitulo = "Cuidado y estética canina"
    elif "salon" in nicho or "salón" in nicho or "peluquer" in nicho or "salon" in nombre or "salón" in nombre or "peluquer" in nombre:
        subtitulo = "Salón y estética"
    elif "conjunto" in nicho or "conjunto" in nombre:
        subtitulo = "Gestión de reservas y novedades"
    else:
        subtitulo = "Atención y reservas"

    return (
        f"✨ *{tenant['nombre']}* — _{subtitulo}_\n"
        "¿Cómo te podemos asistir?\n\n"
        "1. 📅 *Agendar / Reservar* (según duración y horario disponible)\n"
        "2. 🔍 *Consultar mis turnos o reservas activas*\n"
        "3. 📝 *Radicar solicitud / PQRS*\n"
        "4. 📋 *Ver estado de mis solicitudes*\n"
        "5. ❌ *Cancelar mi último turno o reserva activa*\n\n"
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
                            return "Aún no hay opciones configuradas para esta cuenta."
                        lineas = ["Selecciona una opción:\n"]
                        for i, s in enumerate(servicios, start=1):
                            dur_txt = _formatear_duracion(s["duracion_min"])
                            lineas.append(f"{i}. *{s['nombre']}* — {dur_txt}")
                        lineas.append("\nResponde con el *número* (o *0* para volver).")
                        _guardar_sesion(cur, telefono, tenant_id, "eligiendo_servicio", {})
                        return "\n".join(lineas)

                    if cmd == "2":
                        return _ver_citas_activas(cur, telefono, tenant_id)

                    if cmd == "3":
                        _guardar_sesion(cur, telefono, tenant_id, "esperando_unidad_pqrs", {})
                        return "Indica tu *referencia, área o identificación* (ej. *Apto 302 / Caso / Área*):"

                    if cmd == "4":
                        return _ver_pqrs(cur, telefono, tenant_id)

                    if cmd == "5":
                        return _cancelar_ultima_cita(cur, telefono, tenant_id)

                    return _menu_principal_texto(tenant)

                if paso == "eligiendo_servicio":
                    servicios = _listar_servicios(cur, tenant_id)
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
                        return f"*{dia_sel['etiqueta']}* no tiene bloque disponible para *{servicio['nombre']}*. Elige otro día."
                    datos["dia_seleccionado"] = dia_sel
                    _guardar_sesion(cur, telefono, tenant_id, "eligiendo_hora", datos)
                    lineas = [f"🕒 *Horarios disponibles para {dia_sel['etiqueta']}* ({servicio['nombre']}):\n"]
                    for idx, h in enumerate(horas, start=1):
                        lineas.append(f"{idx}. *{h['hora']}* - {h['hora_fin']}")
                    lineas.append("\nResponde con el *número* del horario (o *0* para volver).")
                    return "\n".join(lineas)

                if paso == "eligiendo_hora":
                    dia_sel = datos.get("dia_seleccionado") or {}
                    servicio = datos.get("servicio") or {}
                    horas = dia_sel.get("horas") or []
                    if not cmd.isdigit() or not (1 <= int(cmd) <= len(horas)):
                        return "Escribe el *número* de un horario de la lista (o *0* para volver)."

                    hora_sel = horas[int(cmd) - 1]
                    fecha_base = date.fromisoformat(dia_sel["fecha"])
                    hh, mm = map(int, hora_sel["hora"].split(":"))
                    dt_inicio = datetime.combine(fecha_base, time(hh, mm))
                    dur_min = int(servicio.get("duracion_min") or 30)
                    dt_fin = dt_inicio + timedelta(minutes=dur_min)
                    monto = float(servicio.get("precio") or 0)
                    srv_nombre = servicio.get("nombre", "Atención")
                    fecha_txt = f"{dia_sel.get('etiqueta')} {hora_sel['hora']}"

                    cols_citas = _cols_tabla(cur, "citas")
                    biz_val = _resolver_business_id_valido(cur, cols_citas, tenant_id)
                    if "business_id" in cols_citas:
                        cur.execute(
                            """
                            INSERT INTO citas (
                                tenant_id, business_id, cliente, cliente_telefono, servicio, servicio_nombre,
                                precio, fecha, duracion_total_min, hora_inicio, hora_fin,
                                profesional_id, estado, monto, pagado
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'agendada', %s, FALSE)
                            RETURNING id;
                            """,
                            (
                                tenant_id,
                                biz_val,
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
                    else:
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
                        f"✅ *¡Registro #{cita_id} confirmado!*\n"
                        f"• *Servicio / Trámite:* {srv_nombre} ({_formatear_duracion(dur_min)})\n"
                        f"• *Fecha:* {dia_sel.get('etiqueta')}\n"
                        f"• *Horario:* {hora_sel['hora']} - {hora_sel['hora_fin']}\n"
                        f"• *Estado:* Agendada\n\n"
                        "Escribe *CANCELAR* para liberar este cupo o *MENU* para volver al inicio."
                    )

                if paso == "esperando_unidad_pqrs":
                    datos["unidad"] = texto
                    _guardar_sesion(cur, telefono, tenant_id, "esperando_desc_pqrs", datos)
                    return "Describe brevemente tu solicitud, trámite o novedad:"

                if paso == "esperando_desc_pqrs":
                    unidad = datos.get("unidad", "General")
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
                        f"✅ *Solicitud radicada con éxito*\n"
                        f"• *Radicado:* RAD-{radicado_id}\n"
                        f"• *Referencia:* {unidad}\n"
                        f"• *Estado:* Abierto"
                    )

                _guardar_sesion(cur, telefono, tenant_id, "menu", {})
                return _menu_principal_texto(tenant)
    finally:
        conn.close()


def _ver_citas_activas(cur, telefono: str, tenant_id: int) -> str:
    cond_citas = _condicion_cuenta(cur, "citas")
    cur.execute(
        f"""
        SELECT id, COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, estado
        FROM citas
        WHERE {cond_citas}
          AND COALESCE(cliente_telefono, cliente) = %s
          AND estado NOT IN ('cancelada', 'no_asistio')
        ORDER BY id DESC
        LIMIT 5;
        """,
        _params_cuenta(cur, "citas", tenant_id) + (telefono,),
    )
    rows = cur.fetchall()
    if not rows:
        return "No tienes turnos o reservas activas en este momento. Escribe *1* para agendar."
    lineas = ["📌 *Tus registros activos:*\n"]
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
        return "No tienes solicitudes radicadas todavía. Escribe *MENU* para volver."
    lineas = ["📋 *Tus solicitudes recientes:*\n"]
    for pid, uni, desc, est in rows:
        lineas.append(f"• *RAD-{pid}* ({uni}) — Estado: *{est}* | {desc[:45]}")
    return "\n".join(lineas)


def _cancelar_ultima_cita(cur, telefono: str, tenant_id: int) -> str:
    cond_citas = _condicion_cuenta(cur, "citas")
    cur.execute(
        f"""
        SELECT id, COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin
        FROM citas
        WHERE {cond_citas}
          AND COALESCE(cliente_telefono, cliente) = %s
          AND estado NOT IN ('cancelada', 'no_asistio')
        ORDER BY id DESC
        LIMIT 1;
        """,
        _params_cuenta(cur, "citas", tenant_id) + (telefono,),
    )
    row = cur.fetchone()
    if not row:
        return "No encontré un turno o reserva activa para cancelar. Escribe *MENU* para volver."

    cita_id, serv, h_ini, h_fin = row
    cur.execute(
        f"""
        UPDATE citas
        SET estado = 'cancelada',
            alerta_cancelacion = TRUE,
            reflejado_en_chat = TRUE
        WHERE id = %s AND {cond_citas};
        """,
        (cita_id,) + _params_cuenta(cur, "citas", tenant_id),
    )
    _guardar_sesion(cur, telefono, tenant_id, "menu", {})
    rango_txt = (h_ini.strftime("%Y-%m-%d %H:%M") if h_ini else "") + (f" - {h_fin.strftime('%H:%M')}" if h_fin else "")
    return (
        f"❌ *Registro #{cita_id} cancelado*\n"
        f"El espacio de *{serv}* ({rango_txt}) fue cancelado y liberado automáticamente."
    )


def actualizar_estado_cita_crm(tenant_id: int, cita_id: int, accion: str):
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cond_citas = _condicion_cuenta(cur, "citas")
                if accion == "pagar":
                    cur.execute(
                        f"""
                        UPDATE citas
                        SET pagado = TRUE, estado = 'completada'
                        WHERE id = %s AND {cond_citas};
                        """,
                        (cita_id,) + _params_cuenta(cur, "citas", tenant_id),
                    )
                elif accion == "cancelar":
                    cur.execute(
                        f"""
                        UPDATE citas
                        SET estado = 'cancelada',
                            alerta_cancelacion = TRUE,
                            reflejado_en_chat = TRUE
                        WHERE id = %s AND {cond_citas};
                        """,
                        (cita_id,) + _params_cuenta(cur, "citas", tenant_id),
                    )
                elif accion == "limpiar_alertas":
                    cur.execute(
                        f"""
                        UPDATE citas
                        SET alerta_cancelacion = FALSE
                        WHERE {cond_citas};
                        """,
                        _params_cuenta(cur, "citas", tenant_id),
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
            cond_c = _condicion_cuenta(cur, "citas", "c")
            p_c = _params_cuenta(cur, "citas", tenant_id)

            cur.execute(
                f"""
                SELECT
                    TO_CHAR(gs.dia, 'DD Mon') AS etiqueta,
                    COUNT(c.id) AS total_citas,
                    COALESCE(SUM(CASE WHEN c.pagado = TRUE OR c.estado = 'completada' THEN COALESCE(c.monto, c.precio, 0) ELSE 0 END), 0) AS ingresos
                FROM generate_series(CURRENT_DATE - INTERVAL '13 days', CURRENT_DATE, INTERVAL '1 day') AS gs(dia)
                LEFT JOIN citas c
                    ON {cond_c}
                   AND DATE(COALESCE(c.hora_inicio, CURRENT_TIMESTAMP)) = DATE(gs.dia)
                   AND c.estado NOT IN ('cancelada', 'no_asistio')
                GROUP BY gs.dia
                ORDER BY gs.dia ASC;
                """,
                p_c,
            )
            filas_dias = cur.fetchall()
            dias_labels = [r[0] for r in filas_dias]
            dias_citas = [int(r[1]) for r in filas_dias]
            dias_ingresos = [float(r[2]) for r in filas_dias]

            cur.execute(
                f"""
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
                    ON {cond_c}
                   AND DATE_TRUNC('month', COALESCE(c.hora_inicio, CURRENT_TIMESTAMP)) = gs.mes
                   AND c.estado NOT IN ('cancelada', 'no_asistio')
                GROUP BY gs.mes
                ORDER BY gs.mes ASC;
                """,
                p_c,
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

            cols_citas = _cols_tabla(cur, "citas")
            tiene_fecha = "fecha" in cols_citas
            cond_citas = _condicion_cuenta(cur, "citas")
            p_citas = _params_cuenta(cur, "citas", tenant_id)

            cur.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN DATE(COALESCE(hora_inicio, CURRENT_TIMESTAMP)) = CURRENT_DATE AND estado != 'cancelada' AND (pagado = TRUE OR estado = 'completada') THEN COALESCE(monto, precio, 0) ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN DATE(COALESCE(hora_inicio, CURRENT_TIMESTAMP)) = CURRENT_DATE AND estado != 'cancelada' AND pagado = FALSE AND estado != 'completada' THEN COALESCE(monto, precio, 0) ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN estado != 'cancelada' AND (pagado = TRUE OR estado = 'completada') THEN COALESCE(monto, precio, 0) ELSE 0 END), 0)
                FROM citas
                WHERE {cond_citas};
                """,
                p_citas,
            )
            fin = cur.fetchone() or (0, 0, 0)

            cur.execute(
                f"""
                SELECT id, COALESCE(cliente_telefono, cliente), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, duracion_total_min, estado, reflejado_en_chat
                FROM citas
                WHERE {cond_citas} AND estado = 'cancelada' AND alerta_cancelacion = TRUE
                ORDER BY id DESC
                LIMIT 10;
                """,
                p_citas,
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

            sel_fecha = ", fecha" if tiene_fecha else ""
            cur.execute(
                f"""
                SELECT id, COALESCE(cliente_telefono, cliente), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, duracion_total_min, estado, COALESCE(monto, precio, 0), (pagado OR estado = 'completada'){sel_fecha}
                FROM citas
                WHERE {cond_citas}
                ORDER BY id DESC
                LIMIT 25;
                """,
                p_citas,
            )
            citas = []
            for r in cur.fetchall():
                if r[3]:
                    inicio_txt = r[3].strftime("%Y-%m-%d %H:%M")
                elif tiene_fecha and len(r) > 9 and r[9]:
                    inicio_txt = str(r[9])
                else:
                    inicio_txt = ""

                citas.append({
                    "id": r[0],
                    "telefono": r[1],
                    "servicio": r[2],
                    "inicio": inicio_txt,
                    "fin": r[4].strftime("%H:%M") if r[4] else "",
                    "duracion": r[5] or 30,
                    "estado": r[6],
                    "monto": float(r[7] or 0),
                    "pagado": bool(r[8]),
                })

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
    pqrs_lista = obtener_pqrs_panel(tenant["id"])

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
      <header class="bg-gradient-to-r from-slate-950 via-slate-900 to-indigo-950 text-white shadow-lg border-b border-slate-800">
        <div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <span class="text-xs uppercase tracking-wider text-emerald-400 font-semibold">Motor Operativo por Cliente</span>
            <h1 class="text-xl font-bold flex items-center gap-2 mt-0.5">
              {{ tenant.nombre }}
              <span class="text-xs px-2.5 py-0.5 rounded-full bg-indigo-500/20 border border-indigo-400/30 text-indigo-200">
                Cuenta #{{ tenant.id }}
              </span>
            </h1>
          </div>

          <form action="/admin/cambiar-demo" method="POST" class="flex items-center gap-2">
            <select name="tenant_id" class="bg-slate-800/90 text-white text-sm rounded-xl px-3 py-2 border border-slate-700 focus:outline-none focus:border-emerald-400">
              {% for t in datos.tenants %}
                <option value="{{ t.id }}" {% if t.id == tenant.id %}selected{% endif %}>
                  {{ t.nombre }} (#{{ t.id }})
                </option>
              {% endfor %}
            </select>
            <button type="submit" class="bg-emerald-400 hover:bg-emerald-300 text-slate-950 font-semibold text-sm px-4 py-2 rounded-xl transition">
              Cambiar
            </button>
          </form>
        </div>
      </header>

      <main class="max-w-5xl mx-auto px-4 py-6 space-y-6">
        <section class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200/80">
            <p class="text-xs font-semibold text-slate-500 uppercase">Cobrado Hoy</p>
            <p class="text-2xl font-extrabold text-emerald-600 mt-1">${{ "{:,.0f}".format(datos.cobrado_hoy) }}</p>
            <p class="text-xs text-slate-400 mt-1">Ingresos confirmados hoy</p>
          </div>
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200/80">
            <p class="text-xs font-semibold text-slate-500 uppercase">Por Cobrar Hoy</p>
            <p class="text-2xl font-extrabold text-amber-500 mt-1">${{ "{:,.0f}".format(datos.por_cobrar_hoy) }}</p>
            <p class="text-xs text-slate-400 mt-1">Registros activos del día</p>
          </div>
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200/80">
            <p class="text-xs font-semibold text-slate-500 uppercase">Total Acumulado</p>
            <p class="text-2xl font-extrabold text-indigo-600 mt-1">${{ "{:,.0f}".format(datos.total_acumulado) }}</p>
            <p class="text-xs text-slate-400 mt-1">Histórico pagado en cuenta</p>
          </div>
          <div class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200/80">
            <p class="text-xs font-semibold text-slate-500 uppercase">Alertas Cancelación</p>
            <p class="text-2xl font-extrabold {% if datos.alertas_cancelacion %}text-rose-600{% else %}text-slate-700{% endif %} mt-1">
              {{ datos.alertas_cancelacion|length }}
            </p>
            <p class="text-xs text-slate-400 mt-1">Cupos liberados recientes</p>
          </div>
        </section>

        <section class="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200/80">
            <div class="flex items-center justify-between mb-3">
              <div>
                <h2 class="font-bold text-slate-800 text-sm">📊 Comportamiento Diario (14 días)</h2>
                <p class="text-xs text-slate-400">Registros vs. ingresos cobrados</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full font-semibold {{ 'bg-emerald-100 text-emerald-700' if bi.var_citas_pct >= 0 else 'bg-rose-100 text-rose-700' }}">
                {{ '▲ +' if bi.var_citas_pct >= 0 else '▼ ' }}{{ bi.var_citas_pct }}% mes
              </span>
            </div>
            <div class="h-56"><canvas id="chartDias"></canvas></div>
          </div>

          <div class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200/80">
            <div class="flex items-center justify-between mb-3">
              <div>
                <h2 class="font-bold text-slate-800 text-sm">📈 Tendencia Mensual (6 meses)</h2>
                <p class="text-xs text-slate-400">Evolución mensual de actividad</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full font-semibold {{ 'bg-emerald-100 text-emerald-700' if bi.var_ingresos_pct >= 0 else 'bg-rose-100 text-rose-700' }}">
                {{ '▲ +' if bi.var_ingresos_pct >= 0 else '▼ ' }}{{ bi.var_ingresos_pct }}% ingresos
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
              <button type="submit" class="text-xs bg-rose-600 hover:bg-rose-700 text-white px-3 py-1 rounded-lg font-medium transition">Marcar vistas</button>
            </form>
          </div>
          <div class="space-y-2">
            {% for a in datos.alertas_cancelacion %}
            <div class="bg-white/90 rounded-xl px-3 py-2 flex flex-wrap items-center justify-between text-xs border border-rose-100">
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

        <section class="bg-white rounded-2xl shadow-sm border border-slate-200/80 overflow-hidden">
          <div class="px-5 py-4 border-b border-slate-100 flex items-center justify-between">
            <h2 class="font-bold text-slate-800">📅 Agenda, Turnos y Reservas</h2>
            <span class="text-xs text-slate-400">Duración respetada por servicio</span>
          </div>
          <div class="divide-y divide-slate-100">
            {% for c in datos.citas %}
            <div class="p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 hover:bg-slate-50 transition">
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
                  <button type="submit" class="text-xs bg-emerald-600 hover:bg-emerald-700 text-white px-3 py-1.5 rounded-lg font-medium transition">Cobrar</button>
                </form>
                {% endif %}
                <form action="/admin/cita-accion" method="POST">
                  <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                  <input type="hidden" name="cita_id" value="{{ c.id }}">
                  <input type="hidden" name="accion" value="cancelar">
                  <button type="submit" class="text-xs bg-slate-200 hover:bg-rose-600 hover:text-white text-slate-700 px-3 py-1.5 rounded-lg font-medium transition">Cancelar</button>
                </form>
              </div>
              {% endif %}
            </div>
            {% else %}
            <div class="p-8 text-center text-sm text-slate-400">Aún no hay registros en esta cuenta. Escribe "Hola" al bot para probar.</div>
            {% endfor %}
          </div>
        </section>

        <section class="bg-white rounded-2xl shadow-sm border border-slate-200/80 overflow-hidden">
          <div class="px-5 py-4 border-b border-slate-100">
            <h2 class="font-bold text-slate-800">📝 Solicitudes y Radicados (PQRS)</h2>
          </div>
          <div class="divide-y divide-slate-100">
            {% for p in pqrs_lista %}
            <div class="p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div>
                <span class="text-xs font-bold text-indigo-600">RAD-{{ p.id }}</span> ·
                <span class="text-xs font-semibold text-slate-700">{{ p.unidad }}</span>
                <p class="text-sm text-slate-700 mt-0.5">{{ p.descripcion }}</p>
                <p class="text-xs text-slate-400 mt-0.5">{{ p.fecha }} · {{ p.telefono }}</p>
              </div>
              <span class="self-start sm:self-center text-xs px-2.5 py-1 rounded-full bg-indigo-50 text-indigo-700 font-semibold uppercase">{{ p.estado }}</span>
            </div>
            {% else %}
            <div class="p-6 text-center text-sm text-slate-400">No hay solicitudes radicadas en esta cuenta todavía.</div>
            {% endfor %}
          </div>
        </section>
      </main>

      <script>
        const biData = {{ bi | tojson }};
        new Chart(document.getElementById('chartDias'), {
          data: {
            labels: biData.dias_labels,
            datasets: [
              { type: 'bar', label: 'Ingresos ($)', data: biData.dias_ingresos, backgroundColor: 'rgba(16, 185, 129, 0.75)', borderRadius: 6, yAxisID: 'yIngresos' },
              { type: 'line', label: 'Registros', data: biData.dias_citas, borderColor: '#1e293b', backgroundColor: '#1e293b', tension: 0.35, borderWidth: 2, yAxisID: 'yCitas' }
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
              { label: 'Ingresos Mensuales ($)', data: biData.meses_ingresos, borderColor: '#4f46e5', backgroundColor: 'rgba(79, 70, 229, 0.14)', fill: true, tension: 0.35 },
              { label: 'Total Registros', data: biData.meses_citas, borderColor: '#f59e0b', backgroundColor: '#f59e0b', tension: 0.35 }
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
