import hashlib
import hmac
import json
import os
import re
import secrets
import time as pytime
import unicodedata
from datetime import date, datetime, time, timedelta
import psycopg2
from flask import Blueprint, jsonify, make_response, redirect, render_template_string, request, url_for
from twilio.request_validator import RequestValidator
from twilio.rest import Client as TwilioClient
from twilio.twiml.messaging_response import MessagingResponse
from werkzeug.security import check_password_hash, generate_password_hash

multi_bp = Blueprint("multi_bp", __name__)

MESES_ES = {
    1: "ene", 2: "feb", 3: "mar", 4: "abr", 5: "may", 6: "jun",
    7: "jul", 8: "ago", 9: "sep", 10: "oct", 11: "nov", 12: "dic",
}
DIAS_ES = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
NOMBRES_DIAS_ES = {
    0: "lunes",
    1: "martes",
    2: "miércoles",
    3: "jueves",
    4: "viernes",
    5: "sábado",
    6: "domingo",
}

MODOS_RECORDATORIO_VALIDOS = {
    "24h": "1 día antes (24 h)",
    "1h": "1 hora antes",
    "ambos": "1 día antes y 1 hora antes",
    "ninguno": "Desactivado",
}

UMBRAL_MARGEN_SMS = 1800
TOPE_MENSUAL_SMS = 2000

MAX_INTENTOS_LOGIN = 5
VENTANA_BLOQUEO_SEG = 300
_INTENTOS_FALLIDOS = {}

SERVICIOS_CANINOS_BASE = [
    ("Baño Completo", 45, 60000),
    ("Corte y Estética Canina", 60, 75000),
    ("Baño Medicado / Antipulgas", 50, 65000),
    ("Profilaxis / Cuidado Especial", 40, 50000),
]

SERVICIOS_ODONTOLOGIA_BASE = [
    ("Valoración Odontológica", 30, 50000),
    ("Limpieza / Profilaxis Dental", 45, 90000),
    ("Control de Ortodoncia", 25, 70000),
    ("Blanqueamiento Dental", 60, 280000),
]

SERVICIOS_EDUCACION_BASE = [
    ("Entrevista de Admisión / Visita Campus", 30, 0),
    ("Atención Secretaría Académica / Certificados", 15, 0),
    ("Orientación Psicopedagógica / Bienestar", 45, 0),
    ("Asesoría Financiera / Matrículas y Becas", 30, 0),
]

SERVICIOS_SALON_BASE = [
    ("Corte y Peinado", 40, 30000),
    ("Trenzas / Peinado Extendido", 300, 180000),
    ("Coloración / Tratamiento Capilar", 90, 85000),
]

SERVICIOS_GENERAL_BASE = [
    ("Atención / Consulta Estándar", 30, 0),
    ("Sesión / Valoración Extendida", 60, 0),
    ("Reserva de Espacio / Trámite", 90, 0),
]


def get_db_connection():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("Falta la variable de entorno DATABASE_URL")
    return psycopg2.connect(database_url)


def _ahora_local() -> datetime:
    offset_horas = int(os.environ.get("APP_TZ_OFFSET_HOURS", "-5"))
    return datetime.utcnow() + timedelta(hours=offset_horas)


def _secret_firma() -> str:
    secreto = (os.environ.get("SECRET_KEY") or os.environ.get("ADMIN_KEY") or "").strip()
    if secreto:
        return secreto
    if not getattr(_secret_firma, "_efimero", None):
        _secret_firma._efimero = secrets.token_hex(32)
    return _secret_firma._efimero


def _admin_key_esperada() -> str:
    clave = (os.environ.get("ADMIN_KEY") or "").strip()
    if clave:
        return clave
    if not getattr(_admin_key_esperada, "_efimera", None):
        _admin_key_esperada._efimera = secrets.token_urlsafe(24)
    return _admin_key_esperada._efimera


def _es_entorno_seguro() -> bool:
    if request.is_secure:
        return True
    proto = (request.headers.get("X-Forwarded-Proto") or "").lower()
    if proto == "https":
        return True
    return (os.environ.get("FLASK_ENV") or "").lower() == "production"


def _set_cookie_segura(resp, nombre: str, valor: str, max_age: int = 86400 * 7):
    resp.set_cookie(
        nombre,
        valor,
        httponly=True,
        secure=_es_entorno_seguro(),
        samesite="Lax",
        max_age=max_age,
    )


def _borrar_cookie_segura(resp, nombre: str):
    resp.set_cookie(
        nombre,
        "",
        httponly=True,
        secure=_es_entorno_seguro(),
        samesite="Lax",
        max_age=0,
        expires=0,
    )


def _ip_cliente() -> str:
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or (request.remote_addr or "unknown")


def _esta_bloqueado_login(ambito: str, identificador: str) -> tuple[bool, int]:
    clave = f"{ambito}:{_ip_cliente()}:{_normalizar_nombre(identificador)}"
    ahora = pytime.time()
    registro = _INTENTOS_FALLIDOS.get(clave)
    if not registro:
        return False, 0
    bloqueado_hasta = registro.get("bloqueado_hasta", 0)
    if bloqueado_hasta > ahora:
        return True, int(bloqueado_hasta - ahora) + 1
    if bloqueado_hasta and bloqueado_hasta <= ahora:
        _INTENTOS_FALLIDOS.pop(clave, None)
    return False, 0


def _registrar_intento_fallido(ambito: str, identificador: str):
    clave = f"{ambito}:{_ip_cliente()}:{_normalizar_nombre(identificador)}"
    ahora = pytime.time()
    registro = _INTENTOS_FALLIDOS.get(clave) or {"fallos": 0, "primer_fallo": ahora, "bloqueado_hasta": 0}
    if ahora - registro.get("primer_fallo", ahora) > VENTANA_BLOQUEO_SEG:
        registro = {"fallos": 0, "primer_fallo": ahora, "bloqueado_hasta": 0}
    registro["fallos"] = int(registro.get("fallos", 0)) + 1
    if registro["fallos"] >= MAX_INTENTOS_LOGIN:
        registro["bloqueado_hasta"] = ahora + VENTANA_BLOQUEO_SEG
        registro["fallos"] = 0
    _INTENTOS_FALLIDOS[clave] = registro


def _limpiar_intentos_login(ambito: str, identificador: str):
    clave = f"{ambito}:{_ip_cliente()}:{_normalizar_nombre(identificador)}"
    _INTENTOS_FALLIDOS.pop(clave, None)


def _es_hash_password(valor: str) -> bool:
    if not valor:
        return False
    return valor.startswith("scrypt:") or valor.startswith("pbkdf2:")


def _hashear_password(clave_plana: str) -> str:
    return generate_password_hash(clave_plana.strip(), method="pbkdf2:sha256:260000")


def _verificar_y_migrar_password(tenant_id: int, clave_ingresada: str, clave_almacenada: str) -> bool:
    limpia = (clave_ingresada or "").strip()
    guardada = (clave_almacenada or "").strip()
    if not limpia or not guardada:
        return False
    if _es_hash_password(guardada):
        return check_password_hash(guardada, limpia)
    if hmac.compare_digest(limpia, guardada):
        try:
            actualizar_contrasena_nicho(tenant_id, limpia)
        except Exception:
            pass
        return True
    return False


def _sin_cache(resp):
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


def _normalizar_nombre(texto: str) -> str:
    s = (texto or "").strip().lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s)
    return s


def _normalizar_numero_whatsapp(numero: str) -> str:
    s = (numero or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"\s+", "", s)
    if s.startswith("whatsapp:"):
        cuerpo = s.split(":", 1)[1]
    else:
        cuerpo = s
    cuerpo = re.sub(r"[^0-9+]", "", cuerpo)
    if not cuerpo:
        return ""
    if not cuerpo.startswith("+"):
        cuerpo = f"+{cuerpo}"
    return f"whatsapp:{cuerpo}"


def _parsear_dias_descanso(valor_dias) -> set[int]:
    if not valor_dias:
        return set()
    mapa_nombres = {
        "lun": 0, "lunes": 0, "mon": 0, "monday": 0,
        "mar": 1, "martes": 1, "tue": 1, "tuesday": 1,
        "mie": 2, "miercoles": 2, "miércoles": 2, "wed": 2, "wednesday": 2,
        "jue": 3, "jueves": 3, "thu": 3, "thursday": 3,
        "vie": 4, "viernes": 4, "fri": 4, "friday": 4,
        "sab": 5, "sabado": 5, "sábado": 5, "sat": 5, "saturday": 5,
        "dom": 6, "domingo": 6, "sun": 6, "sunday": 6,
    }
    resultado = set()
    partes = re.split(r"[,;\s]+", _normalizar_nombre(str(valor_dias)))
    for p in partes:
        p = p.strip()
        if not p:
            continue
        if p.isdigit():
            idx = int(p)
            if 0 <= idx <= 6:
                resultado.add(idx)
        elif p in mapa_nombres:
            resultado.add(mapa_nombres[p])
    return resultado


def _formatear_dias_descanso(dias_set: set[int]) -> str:
    if not dias_set:
        return "Ninguno"
    return ", ".join(NOMBRES_DIAS_ES[d] for d in sorted(dias_set))


def _slugify(texto: str, fallback_id: int = 1) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", _normalizar_nombre(texto)).strip("-")
    if not base:
        base = f"negocio-{fallback_id}"
    return base[:60]


def _es_nicho_canino(tnombre: str, tnicho: str) -> bool:
    nicho_norm = _normalizar_nombre(tnicho)
    nom_norm = _normalizar_nombre(tnombre)
    return (
        "canin" in nicho_norm
        or "canin" in nom_norm
        or "dog" in nom_norm
        or "mascota" in nicho_norm
        or "veterinar" in nicho_norm
    )


def _es_nicho_odontologia(tnombre: str, tnicho: str) -> bool:
    nicho_norm = _normalizar_nombre(tnicho)
    nom_norm = _normalizar_nombre(tnombre)
    return (
        "odont" in nicho_norm
        or "dental" in nicho_norm
        or "odont" in nom_norm
        or "dental" in nom_norm
        or "sonris" in nom_norm
        or "ortodonc" in nom_norm
    )


def _es_nicho_educacion(tnombre: str, tnicho: str) -> bool:
    nicho_norm = _normalizar_nombre(tnicho)
    nom_norm = _normalizar_nombre(tnombre)
    return any(
        k in nicho_norm or k in nom_norm
        for k in ("educac", "coleg", "universid", "instituto", "academia", "escuela", "jardin")
    )


def _es_nicho_salon(tnombre: str, tnicho: str) -> bool:
    nicho_norm = _normalizar_nombre(tnicho)
    nom_norm = _normalizar_nombre(tnombre)
    return (
        "salon" in nicho_norm
        or "peluquer" in nicho_norm
        or "estetic" in nicho_norm
        or "salon" in nom_norm
        or "peluquer" in nom_norm
    )


def _ocultar_pqrs_por_nicho(tenant: dict) -> bool:
    nombre_t = (tenant or {}).get("nombre", "")
    nicho_t = (tenant or {}).get("tipo_nicho", "")
    return _es_nicho_canino(nombre_t, nicho_t) or _es_nicho_salon(nombre_t, nicho_t)


def _huella_clave(codigo_acceso: str) -> str:
    return hashlib.sha256((codigo_acceso or "").encode("utf-8")).hexdigest()[:16]


def _firmar_token_nicho(tenant_id: int, codigo_acceso: str) -> str:
    payload = f"{tenant_id}:{_huella_clave(codigo_acceso)}"
    firma = hmac.new(_secret_firma().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{tenant_id}.{firma}"


def _verificar_token_nicho(token: str, tenant_id: int, codigo_acceso: str) -> bool:
    if not token or "." not in token or not codigo_acceso:
        return False
    partes = token.split(".", 1)
    try:
        tid_token = int(partes[0])
    except ValueError:
        return False
    if tid_token != int(tenant_id):
        return False
    esperado = _firmar_token_nicho(tenant_id, codigo_acceso)
    return hmac.compare_digest(token, esperado)


def _firmar_token_admin() -> str:
    clave = _admin_key_esperada()
    return hmac.new(_secret_firma().encode("utf-8"), f"admin:{clave}".encode("utf-8"), hashlib.sha256).hexdigest()


def _esta_autenticado_admin() -> bool:
    token = request.cookies.get("admin_session", "")
    esperado = _firmar_token_admin()
    return bool(token) and hmac.compare_digest(token, esperado)


def _obtener_nicho_autenticado_actual() -> dict | None:
    nicho_sesion_raw = request.cookies.get("nicho_sesion_id", "")
    if not nicho_sesion_raw.isdigit():
        return None
    nicho = obtener_nicho_por_id(int(nicho_sesion_raw))
    if not nicho:
        return None
    if _verificar_token_nicho(
        request.cookies.get(f"nicho_auth_{nicho['id']}", ""),
        nicho["id"],
        nicho["codigo_acceso"],
    ):
        return nicho
    return None


def _validar_firma_twilio() -> bool:
    if (os.environ.get("TWILIO_SKIP_SIGNATURE_CHECK") or "").strip() == "1":
        return True
    auth_token = (os.environ.get("TWILIO_AUTH_TOKEN") or "").strip()
    if not auth_token:
        return True
    firma = request.headers.get("X-Twilio-Signature", "")
    if not firma:
        return False
    validator = RequestValidator(auth_token)
    url_peticion = request.url
    if request.headers.get("X-Forwarded-Proto") == "https" and url_peticion.startswith("http://"):
        url_peticion = "https://" + url_peticion[len("http://"):]
    return validator.validate(url_peticion, request.form.to_dict(), firma)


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


def _siguiente_numero_turno(cur, tenant_id: int) -> int:
    cond_citas = _condicion_cuenta(cur, "citas")
    cur.execute(
        f"""
        SELECT COALESCE(MAX(numero_turno), 0) + 1
        FROM citas
        WHERE {cond_citas};
        """,
        _params_cuenta(cur, "citas", tenant_id),
    )
    return int(cur.fetchone()[0] or 1)


def _periodo_actual_str() -> str:
    return _ahora_local().date().strftime("%Y-%m")


def _registrar_uso_mensaje(cur, tenant_id: int, entrantes: int = 0, salientes: int = 0, periodo: str = None):
    mes = periodo or _periodo_actual_str()
    inc_ent = max(0, int(entrantes or 0))
    inc_sal = max(0, int(salientes or 0))
    inc_tot = inc_ent + inc_sal
    if inc_tot <= 0:
        return
    cur.execute(
        """
        INSERT INTO uso_mensajes_whatsapp (tenant_id, periodo_mes, entrantes, salientes, total_mensajes, actualizado_en)
        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT (tenant_id, periodo_mes)
        DO UPDATE SET
            entrantes = uso_mensajes_whatsapp.entrantes + EXCLUDED.entrantes,
            salientes = uso_mensajes_whatsapp.salientes + EXCLUDED.salientes,
            total_mensajes = uso_mensajes_whatsapp.total_mensajes + EXCLUDED.total_mensajes,
            actualizado_en = CURRENT_TIMESTAMP;
        """,
        (int(tenant_id), mes, inc_ent, inc_sal, inc_tot),
    )


def _resumen_uso_mensual(cur, tenant_id: int, periodo: str = None) -> dict:
    mes = periodo or _periodo_actual_str()
    cur.execute(
        """
        SELECT entrantes, salientes, total_mensajes
        FROM uso_mensajes_whatsapp
        WHERE tenant_id = %s AND periodo_mes = %s;
        """,
        (int(tenant_id), mes),
    )
    row = cur.fetchone()
    entrantes = int(row[0] or 0) if row else 0
    salientes = int(row[1] or 0) if row else 0
    total = int(row[2] or 0) if row else 0

    pct_tope = round((total / TOPE_MENSUAL_SMS) * 100, 1) if TOPE_MENSUAL_SMS > 0 else 0.0
    restantes_margen = max(0, UMBRAL_MARGEN_SMS - total)
    restantes_tope = max(0, TOPE_MENSUAL_SMS - total)
    excedentes = max(0, total - TOPE_MENSUAL_SMS)

    if total >= TOPE_MENSUAL_SMS:
        estado = "tope_superado"
        etiqueta_estado = "Tope 2.000 superado"
    elif total >= UMBRAL_MARGEN_SMS:
        estado = "margen_alerta"
        etiqueta_estado = "En colchón (1.800–2.000)"
    else:
        estado = "normal"
        etiqueta_estado = "Dentro del margen"

    return {
        "periodo_mes": mes,
        "entrantes": entrantes,
        "salientes": salientes,
        "total": total,
        "umbral_margen": UMBRAL_MARGEN_SMS,
        "tope_mensual": TOPE_MENSUAL_SMS,
        "pct_tope": pct_tope,
        "restantes_margen": restantes_margen,
        "restantes_tope": restantes_tope,
        "excedentes": excedentes,
        "estado": estado,
        "etiqueta_estado": etiqueta_estado,
    }


def _sincronizar_servicios_nicho(cur, tid: int, items_esperados: list):
    cond_srv = _condicion_cuenta(cur, "servicios")
    p_srv = _params_cuenta(cur, "servicios", tid)

    cur.execute(
        f"""
        SELECT id, nombre, duracion_min, precio, COALESCE(activo, TRUE)
        FROM servicios
        WHERE {cond_srv}
        ORDER BY id ASC;
        """,
        p_srv,
    )
    actuales = cur.fetchall()
    nombres_esperados_norm = {_normalizar_nombre(nom) for nom, _, _ in items_esperados}

    for srv_id, srv_nom, srv_dur, srv_pre, srv_act in actuales:
        if _normalizar_nombre(srv_nom) not in nombres_esperados_norm and srv_act:
            cur.execute("UPDATE servicios SET activo = FALSE WHERE id = %s;", (srv_id,))

    actuales_por_nombre = {_normalizar_nombre(r[1]): r for r in actuales}
    for i_nom, i_dur, i_pre in items_esperados:
        clave = _normalizar_nombre(i_nom)
        if clave in actuales_por_nombre:
            srv_id = actuales_por_nombre[clave][0]
            cur.execute(
                """
                UPDATE servicios
                SET nombre = %s, duracion_min = %s, precio = %s, activo = TRUE
                WHERE id = %s;
                """,
                (i_nom, i_dur, i_pre, srv_id),
            )
        else:
            cur.execute(
                """
                INSERT INTO servicios (tenant_id, nombre, duracion_min, precio, activo)
                VALUES (%s, %s, %s, %s, TRUE);
                """,
                (tid, i_nom, i_dur, i_pre),
            )


def _poblar_datos_base_nicho(cur, tid: int, tnombre: str, tnicho: str, forzar_sincronizacion: bool = False):
    es_canino = _es_nicho_canino(tnombre, tnicho)
    es_odonto = _es_nicho_odontologia(tnombre, tnicho)
    es_educacion = _es_nicho_educacion(tnombre, tnicho)
    es_salon = _es_nicho_salon(tnombre, tnicho)

    if es_canino and (tnicho or "").lower() != "canino":
        cur.execute("UPDATE tenants SET tipo_nicho = 'canino' WHERE id = %s;", (tid,))
        tnicho = "canino"
    elif not es_canino and es_odonto and (tnicho or "").lower() != "odontologia":
        cur.execute("UPDATE tenants SET tipo_nicho = 'odontologia' WHERE id = %s;", (tid,))
        tnicho = "odontologia"
    elif not es_canino and not es_odonto and es_educacion and (tnicho or "").lower() != "educacion":
        cur.execute("UPDATE tenants SET tipo_nicho = 'educacion' WHERE id = %s;", (tid,))
        tnicho = "educacion"
    elif not es_canino and not es_odonto and not es_educacion and es_salon and (tnicho or "").lower() not in ("salon", "salón"):
        cur.execute("UPDATE tenants SET tipo_nicho = 'salon' WHERE id = %s;", (tid,))
        tnicho = "salon"

    cur.execute("SELECT COUNT(*) FROM profesionales WHERE tenant_id = %s;", (tid,))
    if cur.fetchone()[0] == 0:
        if es_canino:
            cur.execute(
                """
                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, dias_descanso, activo)
                VALUES (%s, %s, %s, '08:00:00', '20:00:00', 30, '', TRUE);
                """,
                (tid, f"Groomer / Estilista {tnombre}", "Estética y Cuidado Canino"),
            )
        elif es_odonto:
            cur.execute(
                """
                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, dias_descanso, activo)
                VALUES (%s, %s, %s, '08:00:00', '19:00:00', 30, '', TRUE);
                """,
                (tid, f"Odontología General {tnombre}", "Salud Oral y Estética Dental"),
            )
        elif es_educacion:
            cur.execute(
                """
                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, dias_descanso, activo)
                VALUES (%s, %s, %s, '07:30:00', '18:00:00', 30, '', TRUE);
                """,
                (tid, f"Atención Institucional {tnombre}", "Admisiones, Secretaría y Bienestar"),
            )
        elif es_salon:
            cur.execute(
                """
                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, dias_descanso, activo)
                VALUES (%s, %s, %s, '08:00:00', '21:00:00', 30, '', TRUE);
                """,
                (tid, f"Estilista / Especialista {tnombre}", "Peluquería y Estética"),
            )
        else:
            cur.execute(
                """
                INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, dias_descanso, activo)
                VALUES (%s, %s, %s, '08:00:00', '19:00:00', 30, '', TRUE);
                """,
                (tid, f"Atención {tnombre}", "General"),
            )

    if es_canino:
        items_base = SERVICIOS_CANINOS_BASE
    elif es_odonto:
        items_base = SERVICIOS_ODONTOLOGIA_BASE
    elif es_educacion:
        items_base = SERVICIOS_EDUCACION_BASE
    elif es_salon:
        items_base = SERVICIOS_SALON_BASE
    else:
        items_base = SERVICIOS_GENERAL_BASE

    cond_srv = _condicion_cuenta(cur, "servicios")
    cur.execute(f"SELECT COUNT(*) FROM servicios WHERE {cond_srv};", _params_cuenta(cur, "servicios", tid))
    total_srv = int(cur.fetchone()[0] or 0)

    if total_srv == 0 or forzar_sincronizacion:
        _sincronizar_servicios_nicho(cur, tid, items_base)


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
                        slug VARCHAR(80),
                        codigo_acceso VARCHAR(255),
                        numero_whatsapp VARCHAR(40),
                        modo_recordatorio VARCHAR(20) NOT NULL DEFAULT '24h',
                        creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS demo_activo BOOLEAN NOT NULL DEFAULT FALSE;")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS tipo_nicho VARCHAR(40) NOT NULL DEFAULT 'general';")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS slug VARCHAR(80);")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS codigo_acceso VARCHAR(255);")
                cur.execute("ALTER TABLE tenants ALTER COLUMN codigo_acceso TYPE VARCHAR(255);")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS numero_whatsapp VARCHAR(40);")
                cur.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS modo_recordatorio VARCHAR(20) NOT NULL DEFAULT '24h';")
                cur.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_tenants_numero_whatsapp
                    ON tenants (numero_whatsapp)
                    WHERE numero_whatsapp IS NOT NULL AND TRIM(numero_whatsapp) != '';
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS uso_mensajes_whatsapp (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL,
                        periodo_mes VARCHAR(7) NOT NULL,
                        entrantes INTEGER NOT NULL DEFAULT 0,
                        salientes INTEGER NOT NULL DEFAULT 0,
                        total_mensajes INTEGER NOT NULL DEFAULT 0,
                        actualizado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (tenant_id, periodo_mes)
                    );
                """)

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
                        dias_descanso VARCHAR(60) NOT NULL DEFAULT '',
                        activo BOOLEAN NOT NULL DEFAULT TRUE
                    );
                """)
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS hora_apertura TIME NOT NULL DEFAULT '08:00:00';")
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS hora_cierre TIME NOT NULL DEFAULT '19:00:00';")
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS paso_min INTEGER NOT NULL DEFAULT 30;")
                cur.execute("ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS dias_descanso VARCHAR(60) NOT NULL DEFAULT '';")

                for ddl in [
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS tenant_id INTEGER;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS numero_turno INTEGER;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS cliente_telefono VARCHAR(50);",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS cliente_nombre VARCHAR(120);",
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
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_24h_enviado BOOLEAN NOT NULL DEFAULT FALSE;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_1h_enviado BOOLEAN NOT NULL DEFAULT FALSE;",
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
                    WITH enumeradas AS (
                        SELECT
                            id,
                            ROW_NUMBER() OVER (
                                PARTITION BY COALESCE(tenant_id, 0)
                                ORDER BY id ASC
                            ) AS seq_nicho
                        FROM citas
                    )
                    UPDATE citas c
                    SET numero_turno = e.seq_nicho
                    FROM enumeradas e
                    WHERE c.id = e.id
                      AND (c.numero_turno IS NULL OR c.numero_turno != e.seq_nicho);
                """)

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
                for ddl_pqrs in [
                    "ALTER TABLE pqrs_casos ADD COLUMN IF NOT EXISTS numero_radicado VARCHAR(40);",
                    "ALTER TABLE pqrs_casos ADD COLUMN IF NOT EXISTS tiempo_respuesta_estimado VARCHAR(80) NOT NULL DEFAULT '24 a 48 horas hábiles';",
                    "ALTER TABLE pqrs_casos ADD COLUMN IF NOT EXISTS respuesta_negocio TEXT;",
                    "ALTER TABLE pqrs_casos ADD COLUMN IF NOT EXISTS cerrado_en TIMESTAMP;",
                ]:
                    cur.execute(ddl_pqrs)

                cur.execute("SELECT COUNT(*) FROM tenants;")
                if cur.fetchone()[0] == 0:
                    cur.execute(
                        """
                        INSERT INTO tenants (nombre, tipo_nicho, demo_activo, slug, codigo_acceso, modo_recordatorio)
                        VALUES ('Peluquería canina', 'canino', TRUE, 'peluqueria-canina', %s, '24h');
                        """,
                        (_hashear_password(secrets.token_urlsafe(12)),),
                    )

                cur.execute("SELECT COUNT(*) FROM tenants WHERE demo_activo = TRUE;")
                if cur.fetchone()[0] == 0:
                    cur.execute("""
                        UPDATE tenants SET demo_activo = TRUE
                        WHERE id = (SELECT id FROM tenants ORDER BY id ASC LIMIT 1);
                    """)

                cur.execute("SELECT id, nombre, tipo_nicho, slug, codigo_acceso FROM tenants ORDER BY id ASC;")
                tenants_existentes = cur.fetchall()
                slugs_usados = {r[3] for r in tenants_existentes if r[3]}

                for tid, tnombre, tnicho, tslug, tcod in tenants_existentes:
                    slug_final = tslug
                    if not slug_final:
                        base_slug = _slugify(tnombre, tid)
                        candidato = base_slug if base_slug not in slugs_usados else f"{base_slug}-{tid}"
                        slugs_usados.add(candidato)
                        slug_final = candidato

                    if not tcod or not str(tcod).strip():
                        cod_final = _hashear_password(secrets.token_urlsafe(12))
                    elif not _es_hash_password(str(tcod).strip()):
                        cod_final = _hashear_password(str(tcod).strip())
                    else:
                        cod_final = str(tcod).strip()

                    if slug_final != tslug or cod_final != tcod:
                        cur.execute(
                            "UPDATE tenants SET slug = %s, codigo_acceso = %s WHERE id = %s;",
                            (slug_final, cod_final, tid),
                        )

                    _poblar_datos_base_nicho(cur, tid, tnombre, tnicho)
    finally:
        conn.close()


def crear_nicho_independiente(
    nombre: str,
    tipo_nicho: str = "general",
    codigo_acceso: str = "",
    marcar_demo: bool = False,
    numero_whatsapp: str = "",
    dias_descanso: str = "",
    modo_recordatorio: str = "24h",
):
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                _sync_secuencia_tenants(cur)
                cur.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM tenants;")
                nuevo_id = cur.fetchone()[0]

                cur.execute("SELECT slug FROM tenants WHERE slug IS NOT NULL;")
                slugs_usados = {r[0] for r in cur.fetchall()}
                base_slug = _slugify(nombre, nuevo_id)
                slug_final = base_slug if base_slug not in slugs_usados else f"{base_slug}-{nuevo_id}"

                clave_plana = (codigo_acceso or "").strip()
                if not clave_plana:
                    clave_plana = secrets.token_urlsafe(10)
                clave_hash = _hashear_password(clave_plana)

                num_wa_norm = _normalizar_numero_whatsapp(numero_whatsapp) or None
                modo_rec = modo_recordatorio if modo_recordatorio in MODOS_RECORDATORIO_VALIDOS else "24h"

                if marcar_demo:
                    cur.execute("UPDATE tenants SET demo_activo = FALSE;")

                nicho_limpio = (tipo_nicho or "general").strip().lower()
                if _es_nicho_canino(nombre, nicho_limpio):
                    nicho_limpio = "canino"
                elif _es_nicho_odontologia(nombre, nicho_limpio):
                    nicho_limpio = "odontologia"
                elif _es_nicho_educacion(nombre, nicho_limpio):
                    nicho_limpio = "educacion"

                cur.execute(
                    """
                    INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo, slug, codigo_acceso, numero_whatsapp, modo_recordatorio)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (nuevo_id, nombre.strip(), nicho_limpio, bool(marcar_demo), slug_final, clave_hash, num_wa_norm, modo_rec),
                )
                _sync_secuencia_tenants(cur)
                _poblar_datos_base_nicho(cur, nuevo_id, nombre.strip(), nicho_limpio, forzar_sincronizacion=True)

                dias_set = _parsear_dias_descanso(dias_descanso)
                if dias_set:
                    dias_str = ",".join(str(d) for d in sorted(dias_set))
                    cur.execute(
                        "UPDATE profesionales SET dias_descanso = %s WHERE tenant_id = %s;",
                        (dias_str, nuevo_id),
                    )
                return {
                    "id": nuevo_id,
                    "nombre": nombre.strip(),
                    "slug": slug_final,
                    "codigo_acceso": clave_hash,
                    "clave_generada": clave_plana if not (codigo_acceso or "").strip() else "",
                    "numero_whatsapp": num_wa_norm or "",
                    "modo_recordatorio": modo_rec,
                }
    finally:
        conn.close()


def actualizar_modo_recordatorio_nicho(tenant_id: int, nuevo_modo: str) -> tuple[bool, str]:
    modo_limpio = (nuevo_modo or "").strip().lower()
    if modo_limpio not in MODOS_RECORDATORIO_VALIDOS:
        return False, "Opción de recordatorio no válida."
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tenants SET modo_recordatorio = %s WHERE id = %s;",
                    (modo_limpio, int(tenant_id)),
                )
                if cur.rowcount > 0:
                    return True, f"Recordatorios configurados: {MODOS_RECORDATORIO_VALIDOS[modo_limpio]}."
                return False, "No se encontró el negocio."
    finally:
        conn.close()


def actualizar_nombre_nicho(tenant_id: int, nuevo_nombre: str) -> tuple[bool, str]:
    nombre_limpio = re.sub(r"\s+", " ", (nuevo_nombre or "")).strip()
    if len(nombre_limpio) < 2:
        return False, "El nombre del negocio debe tener al menos 2 caracteres."
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, nombre FROM tenants;")
                objetivo_norm = _normalizar_nombre(nombre_limpio)
                for tid_row, tnom_row in cur.fetchall():
                    if int(tid_row) != int(tenant_id) and _normalizar_nombre(tnom_row) == objetivo_norm:
                        return False, "Ya existe otro negocio con ese mismo nombre."

                cur.execute(
                    "UPDATE tenants SET nombre = %s WHERE id = %s;",
                    (nombre_limpio, int(tenant_id)),
                )
                if cur.rowcount > 0:
                    return True, f"Nombre del negocio actualizado a '{nombre_limpio}'."
                return False, "No se encontró el negocio."
    finally:
        conn.close()


def actualizar_dias_descanso_nicho(tenant_id: int, dias_descanso_raw: str) -> tuple[bool, str]:
    dias_set = _parsear_dias_descanso(dias_descanso_raw)
    dias_str = ",".join(str(d) for d in sorted(dias_set))
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE profesionales SET dias_descanso = %s WHERE tenant_id = %s;",
                    (dias_str, int(tenant_id)),
                )
                if cur.rowcount == 0:
                    cur.execute("SELECT nombre FROM tenants WHERE id = %s;", (int(tenant_id),))
                    r = cur.fetchone()
                    if not r:
                        return False, "No se encontró el negocio."
                    cur.execute(
                        """
                        INSERT INTO profesionales (tenant_id, nombre, especialidad, hora_apertura, hora_cierre, paso_min, dias_descanso, activo)
                        VALUES (%s, %s, 'General', '08:00:00', '19:00:00', 30, %s, TRUE);
                        """,
                        (int(tenant_id), f"Atención {r[0]}", dias_str),
                    )
                if dias_set:
                    return True, f"Días sin servicio configurados: {_formatear_dias_descanso(dias_set)}."
                return True, "Sin días de descanso fijos (atiende todos los días)."
    finally:
        conn.close()


def actualizar_numero_whatsapp_nicho(tenant_id: int, nuevo_numero: str) -> tuple[bool, str]:
    num_norm = _normalizar_numero_whatsapp(nuevo_numero)
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                if not num_norm:
                    cur.execute(
                        "UPDATE tenants SET numero_whatsapp = NULL WHERE id = %s;",
                        (int(tenant_id),),
                    )
                    return True, "Número de WhatsApp desvinculado."

                cur.execute(
                    """
                    SELECT id, nombre
                    FROM tenants
                    WHERE numero_whatsapp = %s AND id != %s
                    LIMIT 1;
                    """,
                    (num_norm, int(tenant_id)),
                )
                dup = cur.fetchone()
                if dup:
                    return False, f"Ese número ya está asignado a '{dup[1]}' (#{dup[0]})."

                cur.execute(
                    "UPDATE tenants SET numero_whatsapp = %s WHERE id = %s;",
                    (num_norm, int(tenant_id)),
                )
                if cur.rowcount > 0:
                    return True, f"Número {num_norm} asignado correctamente."
                return False, "No se encontró el negocio."
    finally:
        conn.close()


def eliminar_nicho_admin(tenant_id: int) -> tuple[bool, str]:
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM tenants;")
                if int(cur.fetchone()[0] or 0) <= 1:
                    return False, "No puedes eliminar el único negocio registrado."

                cur.execute("SELECT nombre, demo_activo FROM tenants WHERE id = %s;", (int(tenant_id),))
                row = cur.fetchone()
                if not row:
                    return False, "El negocio ya no existe."
                nombre_t, era_demo = row[0], bool(row[1])

                cur.execute("DELETE FROM sesiones_chat WHERE tenant_id = %s;", (int(tenant_id),))
                cur.execute("DELETE FROM uso_mensajes_whatsapp WHERE tenant_id = %s;", (int(tenant_id),))
                cur.execute("DELETE FROM pqrs_casos WHERE tenant_id = %s;", (int(tenant_id),))
                cur.execute("DELETE FROM citas WHERE tenant_id = %s;", (int(tenant_id),))
                cur.execute("DELETE FROM profesionales WHERE tenant_id = %s;", (int(tenant_id),))
                cur.execute("DELETE FROM servicios WHERE tenant_id = %s;", (int(tenant_id),))
                cur.execute("DELETE FROM tenants WHERE id = %s;", (int(tenant_id),))

                if era_demo:
                    cur.execute("""
                        UPDATE tenants SET demo_activo = TRUE
                        WHERE id = (SELECT id FROM tenants ORDER BY id ASC LIMIT 1);
                    """)
                _sync_secuencia_tenants(cur)
                return True, f"Negocio '{nombre_t}' (#{tenant_id}) eliminado."
    finally:
        conn.close()


def actualizar_contrasena_nicho(tenant_id: int, nueva_clave: str) -> bool:
    clave_limpia = (nueva_clave or "").strip()
    if len(clave_limpia) < 4:
        return False
    clave_hash = _hashear_password(clave_limpia)
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tenants SET codigo_acceso = %s WHERE id = %s;",
                    (clave_hash, int(tenant_id)),
                )
                return cur.rowcount > 0
    finally:
        conn.close()


def buscar_nicho_por_nombre_y_clave(nombre_ingresado: str, clave_ingresada: str):
    objetivo_norm = _normalizar_nombre(nombre_ingresado)
    clave_limpia = (clave_ingresada or "").strip()
    if not objetivo_norm or not clave_limpia:
        return None

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nombre, tipo_nicho, slug, codigo_acceso, demo_activo, numero_whatsapp, modo_recordatorio FROM tenants ORDER BY id ASC;")
            for tid, tnombre, tnicho, tslug, tcod, tdemo, twa, trec in cur.fetchall():
                if _normalizar_nombre(tnombre) == objetivo_norm:
                    clave_bd = (tcod or "").strip()
                    if _verificar_y_migrar_password(tid, clave_limpia, clave_bd):
                        nicho_refrescado = obtener_nicho_por_id(tid)
                        return nicho_refrescado or {
                            "id": tid,
                            "nombre": tnombre,
                            "tipo_nicho": (tnicho or "general").lower(),
                            "slug": tslug,
                            "codigo_acceso": clave_bd,
                            "demo_activo": bool(tdemo),
                            "numero_whatsapp": twa or "",
                            "modo_recordatorio": trec or "24h",
                        }
            return None
    finally:
        conn.close()


def existe_nicho_por_nombre(nombre_ingresado: str) -> bool:
    objetivo_norm = _normalizar_nombre(nombre_ingresado)
    if not objetivo_norm:
        return False
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT nombre FROM tenants;")
            for (tnombre,) in cur.fetchall():
                if _normalizar_nombre(tnombre) == objetivo_norm:
                    return True
            return False
    finally:
        conn.close()


def obtener_nicho_por_id(tenant_id: int):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, nombre, tipo_nicho, slug, codigo_acceso, demo_activo, numero_whatsapp, COALESCE(modo_recordatorio, '24h')
                FROM tenants
                WHERE id = %s
                LIMIT 1;
                """,
                (int(tenant_id),),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "nombre": row[1],
                "tipo_nicho": (row[2] or "general").lower(),
                "slug": row[3],
                "codigo_acceso": row[4] or "",
                "demo_activo": bool(row[5]),
                "numero_whatsapp": row[6] or "",
                "modo_recordatorio": row[7] or "24h",
            }
    finally:
        conn.close()


def obtener_nicho_por_slug(slug: str):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, nombre, tipo_nicho, slug, codigo_acceso, demo_activo, numero_whatsapp, COALESCE(modo_recordatorio, '24h')
                FROM tenants
                WHERE LOWER(slug) = LOWER(%s)
                LIMIT 1;
                """,
                (slug,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "nombre": row[1],
                "tipo_nicho": (row[2] or "general").lower(),
                "slug": row[3],
                "codigo_acceso": row[4] or "",
                "demo_activo": bool(row[5]),
                "numero_whatsapp": row[6] or "",
                "modo_recordatorio": row[7] or "24h",
            }
    finally:
        conn.close()


def etiqueta_fecha_corta(d: date) -> str:
    return f"{DIAS_ES[d.weekday()]} {d.day} {MESES_ES[d.month]}"


def obtener_tenant_activo(cur):
    cur.execute(
        """
        SELECT id, nombre, tipo_nicho, slug, numero_whatsapp, COALESCE(modo_recordatorio, '24h')
        FROM tenants
        WHERE demo_activo = TRUE
        ORDER BY id ASC
        LIMIT 1;
        """
    )
    row = cur.fetchone()
    if row:
        return {
            "id": row[0],
            "nombre": row[1],
            "tipo_nicho": (row[2] or "general").lower(),
            "slug": row[3],
            "numero_whatsapp": row[4] or "",
            "modo_recordatorio": row[5] or "24h",
        }

    cur.execute("SELECT id, nombre, tipo_nicho, slug, numero_whatsapp, COALESCE(modo_recordatorio, '24h') FROM tenants ORDER BY id ASC LIMIT 1;")
    fallback = cur.fetchone()
    if fallback:
        return {
            "id": fallback[0],
            "nombre": fallback[1],
            "tipo_nicho": (fallback[2] or "general").lower(),
            "slug": fallback[3],
            "numero_whatsapp": fallback[4] or "",
            "modo_recordatorio": fallback[5] or "24h",
        }

    return {
        "id": 1,
        "nombre": "Peluquería canina",
        "tipo_nicho": "canino",
        "slug": "peluqueria-canina",
        "numero_whatsapp": "",
        "modo_recordatorio": "24h",
    }


def obtener_tenant_por_numero_whatsapp(cur, numero_to: str):
    num_norm = _normalizar_numero_whatsapp(numero_to)
    if num_norm:
        cur.execute(
            """
            SELECT id, nombre, tipo_nicho, slug, numero_whatsapp, COALESCE(modo_recordatorio, '24h')
            FROM tenants
            WHERE numero_whatsapp = %s
            LIMIT 1;
            """,
            (num_norm,),
        )
        row = cur.fetchone()
        if row:
            return {
                "id": row[0],
                "nombre": row[1],
                "tipo_nicho": (row[2] or "general").lower(),
                "slug": row[3],
                "numero_whatsapp": row[4] or "",
                "modo_recordatorio": row[5] or "24h",
            }
    return obtener_tenant_activo(cur)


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


def _obtener_dias_descanso_nicho(cur, tenant_id: int) -> set[int]:
    cur.execute(
        """
        SELECT dias_descanso
        FROM profesionales
        WHERE tenant_id = %s AND activo = TRUE
        ORDER BY id ASC;
        """,
        (tenant_id,),
    )
    rows = cur.fetchall()
    if not rows:
        return set()
    sets_por_prof = [_parsear_dias_descanso(r[0]) for r in rows]
    if not sets_por_prof:
        return set()
    return set.intersection(*sets_por_prof)


def obtener_horas_disponibles(
    cur,
    tenant_id: int,
    fecha_obj: date,
    duracion_min: int,
    apertura_defecto: time = time(8, 0),
    cierre_defecto: time = time(21, 0),
    paso_defecto: int = 30,
):
    duracion = timedelta(minutes=max(15, int(duracion_min or 30)))

    cur.execute(
        """
        SELECT id, nombre, hora_apertura, hora_cierre, paso_min, dias_descanso
        FROM profesionales
        WHERE tenant_id = %s AND activo = TRUE
        ORDER BY id ASC;
        """,
        (tenant_id,),
    )
    rows_prof = cur.fetchall()
    profesionales_cfg = []
    if rows_prof:
        for pid, pnom, h_ap, h_ci, paso_p, d_desc in rows_prof:
            dias_no_atiende = _parsear_dias_descanso(d_desc)
            if fecha_obj.weekday() in dias_no_atiende:
                continue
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
    else:
        profesionales_cfg.append({
            "id": None,
            "nombre": "Atención General",
            "apertura": apertura_defecto,
            "cierre": cierre_defecto,
            "paso": timedelta(minutes=max(15, int(paso_defecto or 30))),
        })

    if not profesionales_cfg:
        return []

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
    ahora_loc = _ahora_local()

    for prof in profesionales_cfg:
        pid = prof["id"]
        inicio_jornada = datetime.combine(fecha_obj, prof["apertura"])
        fin_jornada = datetime.combine(fecha_obj, prof["cierre"])
        paso = prof["paso"]

        candidato = inicio_jornada
        while candidato + duracion <= fin_jornada:
            if fecha_obj == ahora_loc.date() and candidato <= ahora_loc:
                candidato += paso
                continue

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
    hoy = _ahora_local().date()
    dias_descanso_nicho = _obtener_dias_descanso_nicho(cur, tenant_id)
    dias = []
    for offset in range(dias_adelante):
        d = hoy + timedelta(days=offset)
        sin_servicio = d.weekday() in dias_descanso_nicho
        horas = [] if sin_servicio else obtener_horas_disponibles(cur, tenant_id, d, duracion_min)
        dias.append({
            "fecha": d.isoformat(),
            "etiqueta": etiqueta_fecha_corta(d),
            "nombre_dia": NOMBRES_DIAS_ES[d.weekday()],
            "sin_servicio": sin_servicio,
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


def _formatear_precio_cop(precio) -> str:
    val = int(round(float(precio or 0)))
    return f"${val:,}".replace(",", ".")


def formatear_calendario(titulo_servicio: str, duracion_min: int, dias: list) -> str:
    dur_txt = _formatear_duracion(duracion_min)
    lineas = [f"📅 *Disponibilidad — {titulo_servicio} ({dur_txt})*\n"]
    dias_sin_servicio = []

    for idx, d in enumerate(dias, start=1):
        if d.get("sin_servicio"):
            lineas.append(f"{idx}. *{d['etiqueta']}* — 🚫 *No hay servicio* (día de descanso)")
            dias_sin_servicio.append(f"{d['nombre_dia']} ({d['etiqueta']})")
        elif d["cupos"] > 0:
            sufijo = "cupo libre" if d["cupos"] == 1 else "cupos libres"
            lineas.append(f"{idx}. *{d['etiqueta']}* — {d['cupos']} {sufijo}")
        else:
            lineas.append(f"{idx}. *{d['etiqueta']}* — Sin cupo disponible")

    if dias_sin_servicio:
        lineas.append(f"\n⚠️ *Días sin servicio:* {', '.join(dias_sin_servicio)}.")

    lineas.append("Responde con el *número* de un día con servicio para ver las horas (o *0* para volver al menú).")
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


def _obtener_nombre_cliente_previo(cur, telefono: str, tenant_id: int) -> str:
    cond_citas = _condicion_cuenta(cur, "citas")
    cur.execute(
        f"""
        SELECT cliente_nombre
        FROM citas
        WHERE {cond_citas}
          AND COALESCE(cliente_telefono, cliente) = %s
          AND cliente_nombre IS NOT NULL
          AND TRIM(cliente_nombre) != ''
        ORDER BY id DESC
        LIMIT 1;
        """,
        _params_cuenta(cur, "citas", tenant_id) + (telefono,),
    )
    row = cur.fetchone()
    return (row[0] or "").strip() if row else ""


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


def _listar_todos_servicios_panel(cur, tenant_id: int):
    cond_srv = _condicion_cuenta(cur, "servicios")
    cur.execute(
        f"""
        SELECT id, nombre, duracion_min, COALESCE(precio, 0), COALESCE(activo, TRUE)
        FROM servicios
        WHERE {cond_srv}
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
            "activo": bool(r[4]),
        }
        for r in cur.fetchall()
    ]


def crear_servicio_nicho(tenant_id: int, nombre: str, duracion_min: int, precio: float) -> tuple[bool, str]:
    nombre_limpio = re.sub(r"\s+", " ", (nombre or "")).strip()
    if len(nombre_limpio) < 2:
        return False, "El nombre del servicio debe tener al menos 2 caracteres."
    dur = max(5, int(duracion_min or 30))
    pre = max(0.0, float(precio or 0))
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO servicios (tenant_id, nombre, duracion_min, precio, activo)
                    VALUES (%s, %s, %s, %s, TRUE);
                    """,
                    (int(tenant_id), nombre_limpio, dur, pre),
                )
        return True, f"Servicio '{nombre_limpio}' agregado."
    finally:
        conn.close()


def actualizar_servicio_nicho(
    tenant_id: int,
    servicio_id: int,
    nombre: str,
    duracion_min: int,
    precio: float,
    activo: bool = True,
) -> tuple[bool, str]:
    nombre_limpio = re.sub(r"\s+", " ", (nombre or "")).strip()
    if len(nombre_limpio) < 2:
        return False, "El nombre del servicio debe tener al menos 2 caracteres."
    dur = max(5, int(duracion_min or 30))
    pre = max(0.0, float(precio or 0))
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cond_srv = _condicion_cuenta(cur, "servicios")
                cur.execute(
                    f"""
                    UPDATE servicios
                    SET nombre = %s,
                        duracion_min = %s,
                        precio = %s,
                        activo = %s
                    WHERE id = %s AND {cond_srv};
                    """,
                    (nombre_limpio, dur, pre, bool(activo), int(servicio_id)) + _params_cuenta(cur, "servicios", int(tenant_id)),
                )
                if cur.rowcount > 0:
                    return True, f"Servicio '{nombre_limpio}' actualizado."
                return False, "No se encontró el servicio en este negocio."
    finally:
        conn.close()


def eliminar_servicio_nicho(tenant_id: int, servicio_id: int) -> tuple[bool, str]:
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cond_srv = _condicion_cuenta(cur, "servicios")
                p_srv = _params_cuenta(cur, "servicios", int(tenant_id))
                cur.execute(
                    f"""
                    SELECT nombre
                    FROM servicios
                    WHERE id = %s AND {cond_srv};
                    """,
                    (int(servicio_id),) + p_srv,
                )
                row_srv = cur.fetchone()
                if not row_srv:
                    return False, "No se encontró el servicio en este negocio."
                nombre_srv = row_srv[0]

                cond_citas = _condicion_cuenta(cur, "citas")
                p_citas = _params_cuenta(cur, "citas", int(tenant_id))
                patron_like = f"%{nombre_srv}%"
                cur.execute(
                    f"""
                    SELECT COUNT(*)
                    FROM citas
                    WHERE {cond_citas}
                      AND (
                          LOWER(COALESCE(servicio_nombre, servicio, '')) = LOWER(%s)
                          OR LOWER(COALESCE(servicio_nombre, servicio, '')) LIKE LOWER(%s)
                      );
                    """,
                    p_citas + (nombre_srv, patron_like),
                )
                citas_asociadas = int(cur.fetchone()[0] or 0)
                if citas_asociadas > 0:
                    return (
                        False,
                        f"No se puede eliminar '{nombre_srv}' porque tiene {citas_asociadas} cita(s) registrada(s). Desmárcalo como Activo para ocultarlo.",
                    )

                cur.execute(
                    f"""
                    DELETE FROM servicios
                    WHERE id = %s AND {cond_srv};
                    """,
                    (int(servicio_id),) + p_srv,
                )
                if cur.rowcount > 0:
                    return True, f"Servicio '{nombre_srv}' eliminado."
                return False, "No se pudo eliminar el servicio."
    finally:
        conn.close()


def actualizar_pqrs_negocio(
    tenant_id: int,
    pqrs_id: int,
    respuesta_negocio: str,
    cerrar: bool = False,
) -> tuple[bool, str]:
    resp_limpia = (respuesta_negocio or "").strip()
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, COALESCE(numero_radicado, ''), estado, COALESCE(respuesta_negocio, '')
                    FROM pqrs_casos
                    WHERE id = %s AND tenant_id = %s;
                    """,
                    (int(pqrs_id), int(tenant_id)),
                )
                row = cur.fetchone()
                if not row:
                    return False, "No se encontró el radicado en este negocio."

                rad_codigo = row[1] or f"RAD-{row[0]}"
                resp_final = resp_limpia if resp_limpia else row[3]

                if cerrar:
                    if not resp_final:
                        return False, f"Escribe una respuesta antes de cerrar el radicado {rad_codigo}."
                    cur.execute(
                        """
                        UPDATE pqrs_casos
                        SET numero_radicado = COALESCE(NULLIF(numero_radicado, ''), %s),
                            respuesta_negocio = %s,
                            estado = 'cerrado',
                            cerrado_en = COALESCE(cerrado_en, CURRENT_TIMESTAMP)
                        WHERE id = %s AND tenant_id = %s;
                        """,
                        (rad_codigo, resp_final, int(pqrs_id), int(tenant_id)),
                    )
                    return True, f"Radicado {rad_codigo} cerrado con respuesta visible para el cliente."

                nuevo_estado = "respondido" if resp_final else "abierto"
                cur.execute(
                    """
                    UPDATE pqrs_casos
                    SET numero_radicado = COALESCE(NULLIF(numero_radicado, ''), %s),
                        respuesta_negocio = %s,
                        estado = %s
                    WHERE id = %s AND tenant_id = %s;
                    """,
                    (rad_codigo, resp_final, nuevo_estado, int(pqrs_id), int(tenant_id)),
                )
                return True, f"Respuesta guardada para {rad_codigo} (estado: {nuevo_estado})."
    finally:
        conn.close()


def _menu_principal_texto(tenant: dict, nombre_cliente: str = "") -> str:
    nicho = (tenant.get("tipo_nicho") or "").lower()
    nombre = (tenant.get("nombre") or "")
    saludo_cliente = f"Hola *{nombre_cliente}* 👋, " if nombre_cliente else ""

    if _es_nicho_canino(nombre, nicho):
        return (
            f"🐾 *{tenant['nombre']}* — _Peluquería y estética canina_\n"
            f"{saludo_cliente}¿en qué podemos ayudar a tu mascota hoy?\n\n"
            "1. 🛁 *Agendar baño, corte o estética canina* (ej. Baño Completo $60.000)\n"
            "2. 🔍 *Consultar turnos activos de mi mascota*\n"
            "3. 📝 *Reportar novedad o solicitud*\n"
            "4. 📋 *Ver estado de mis solicitudes*\n"
            "5. ❌ *Cancelar mi último turno*\n\n"
            "Escribe el *número* de la opción."
        )
    if _es_nicho_odontologia(nombre, nicho):
        return (
            f"🦷 *{tenant['nombre']}* — _Atención Odontológica_\n"
            f"{saludo_cliente}¿cómo te podemos ayudar hoy?\n\n"
            "1. 📅 *Agendar cita odontológica* (Valoración, Limpieza, Ortodoncia)\n"
            "2. 🔍 *Consultar mis citas activas*\n"
            "3. 📝 *Radicar solicitud o novedad*\n"
            "4. 📋 *Ver estado de mis solicitudes*\n"
            "5. ❌ *Cancelar mi última cita*\n\n"
            "Escribe el *número* de la opción."
        )
    if _es_nicho_educacion(nombre, nicho):
        return (
            f"🎓 *{tenant['nombre']}* — _Atención Institucional y Admisiones_\n"
            f"{saludo_cliente}¿en qué podemos ayudarte hoy?\n\n"
            "1. 📅 *Agendar cita* (Admisiones, Secretaría, Bienestar o Cartera)\n"
            "2. 🔍 *Consultar mis citas agendadas*\n"
            "3. 📝 *Radicar solicitud o certificado (PQRS)*\n"
            "4. 📋 *Ver estado de mis solicitudes*\n"
            "5. ❌ *Cancelar mi última cita*\n\n"
            "Escribe el *número* de la opción."
        )
    if _es_nicho_salon(nombre, nicho):
        subtitulo = "Salón y estética"
    elif "conjunto" in nicho or "conjunto" in _normalizar_nombre(nombre):
        subtitulo = "Gestión de reservas y novedades"
    else:
        subtitulo = "Atención y reservas"

    return (
        f"✨ *{tenant['nombre']}* — _{subtitulo}_\n"
        f"{saludo_cliente}¿cómo te podemos asistir?\n\n"
        "1. 📅 *Agendar / Reservar* (según duración y horario disponible)\n"
        "2. 🔍 *Consultar mis turnos o reservas activas*\n"
        "3. 📝 *Radicar solicitud / PQRS*\n"
        "4. 📋 *Ver estado de mis solicitudes*\n"
        "5. ❌ *Cancelar mi último turno o reserva activa*\n\n"
        "Escribe el *número* de la opción."
    )


def _registrar_cita_confirmada(cur, tenant: dict, telefono: str, datos: dict, nombre_cliente: str) -> str:
    tenant_id = tenant["id"]
    dia_sel = datos.get("dia_seleccionado") or {}
    servicio = datos.get("servicio") or {}
    hora_sel = datos.get("hora_seleccionada") or {}

    fecha_base = date.fromisoformat(dia_sel["fecha"])
    hh, mm = map(int, hora_sel["hora"].split(":"))
    dt_inicio = datetime.combine(fecha_base, time(hh, mm))
    dur_min = int(servicio.get("duracion_min") or 30)
    dt_fin = dt_inicio + timedelta(minutes=dur_min)
    monto = float(servicio.get("precio") or 0)
    srv_nombre = servicio.get("nombre", "Atención")
    fecha_txt = f"{dia_sel.get('etiqueta')} {hora_sel['hora']}"
    numero_turno = _siguiente_numero_turno(cur, tenant_id)

    cols_citas = _cols_tabla(cur, "citas")
    biz_val = _resolver_business_id_valido(cur, cols_citas, tenant_id)
    if "business_id" in cols_citas:
        cur.execute(
            """
            INSERT INTO citas (
                tenant_id, business_id, numero_turno, cliente, cliente_telefono, cliente_nombre,
                servicio, servicio_nombre, precio, fecha, duracion_total_min, hora_inicio, hora_fin,
                profesional_id, estado, monto, pagado
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'agendada', %s, FALSE)
            RETURNING id;
            """,
            (
                tenant_id,
                biz_val,
                numero_turno,
                telefono,
                telefono,
                nombre_cliente,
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
                tenant_id, numero_turno, cliente, cliente_telefono, cliente_nombre,
                servicio, servicio_nombre, precio, fecha, duracion_total_min, hora_inicio, hora_fin,
                profesional_id, estado, monto, pagado
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'agendada', %s, FALSE)
            RETURNING id;
            """,
            (
                tenant_id,
                numero_turno,
                telefono,
                telefono,
                nombre_cliente,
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
    cur.fetchone()
    _guardar_sesion(cur, telefono, tenant_id, "menu", {})

    tarifa_linea = f"• *Tarifa referencia:* {_formatear_precio_cop(monto)}\n" if monto > 0 else ""
    cliente_linea = f"• *Cliente:* {nombre_cliente}\n" if nombre_cliente else ""
    return (
        f"✅ *¡Turno #{numero_turno} confirmado en {tenant['nombre']}!*\n"
        f"{cliente_linea}"
        f"• *Servicio:* {srv_nombre} ({_formatear_duracion(dur_min)})\n"
        f"{tarifa_linea}"
        f"• *Fecha:* {dia_sel.get('etiqueta')}\n"
        f"• *Horario:* {hora_sel['hora']} - {hora_sel['hora_fin']}\n"
        f"• *Estado:* Agendada\n\n"
        "Escribe *CANCELAR* para liberar este cupo o *MENU* para volver al inicio."
    )


def _generar_respuesta_bot(cur, tenant: dict, telefono: str, texto: str, cmd: str) -> str:
    tenant_id = tenant["id"]
    paso, datos = _cargar_sesion(cur, telefono, tenant_id)
    nombre_previo = _obtener_nombre_cliente_previo(cur, telefono, tenant_id)

    if cmd in ("hola", "menu", "menú", "inicio", "0"):
        _guardar_sesion(cur, telefono, tenant_id, "menu", {})
        return _menu_principal_texto(tenant, nombre_previo)

    if cmd == "cancelar":
        return _cancelar_ultima_cita(cur, telefono, tenant_id)

    if paso == "menu":
        if cmd == "1":
            servicios = _listar_servicios(cur, tenant_id)
            if not servicios:
                return "Aún no hay servicios configurados para este negocio."
            es_canino = _es_nicho_canino(tenant.get("nombre", ""), tenant.get("tipo_nicho", ""))
            es_odonto = _es_nicho_odontologia(tenant.get("nombre", ""), tenant.get("tipo_nicho", ""))
            es_edu = _es_nicho_educacion(tenant.get("nombre", ""), tenant.get("tipo_nicho", ""))
            if es_canino:
                titulo = "🛁 *Servicios y tarifas de referencia (Peluquería canina):*\n"
            elif es_odonto:
                titulo = "🦷 *Servicios odontológicos disponibles:*\n"
            elif es_edu:
                titulo = "🎓 *Trámites y citas institucionales disponibles:*\n"
            else:
                titulo = "Selecciona una o varias opciones:\n"
            lineas = [titulo]
            for i, s in enumerate(servicios, start=1):
                dur_txt = _formatear_duracion(s["duracion_min"])
                precio_num = float(s.get("precio") or 0)
                precio_txt = f" — *{_formatear_precio_cop(precio_num)}*" if precio_num > 0 else ""
                lineas.append(f"{i}. *{s['nombre']}* ({dur_txt}){precio_txt}")
            lineas.append(
                "\nResponde con el *número* de la opción, o *varios separados por coma* si deseas combinarlos "
                "(ej. *1, 2*) — o *0* para volver."
            )
            _guardar_sesion(cur, telefono, tenant_id, "eligiendo_servicio", {})
            return "\n".join(lineas)

        if cmd == "2":
            return _ver_citas_activas(cur, telefono, tenant_id)

        if cmd == "3":
            _guardar_sesion(cur, telefono, tenant_id, "esperando_unidad_pqrs", {})
            if _es_nicho_educacion(tenant.get("nombre", ""), tenant.get("tipo_nicho", "")):
                return "Indica tu *nombre completo y documento, código estudiantil o curso*:"
            return "Indica tu *nombre completo, identificación o referencia*:"

        if cmd == "4":
            return _ver_pqrs(cur, telefono, tenant_id)

        if cmd == "5":
            return _cancelar_ultima_cita(cur, telefono, tenant_id)

        return _menu_principal_texto(tenant, nombre_previo)

    if paso == "eligiendo_servicio":
        servicios = _listar_servicios(cur, tenant_id)
        tokens = [t for t in re.split(r"[,;+\s]+|\by\b", cmd) if t]
        if not tokens or not all(t.isdigit() and 1 <= int(t) <= len(servicios) for t in tokens):
            return (
                "Por favor escribe un *número* válido de la lista o *varios separados por coma* "
                "(ej. *1, 2*), o *0* para volver."
            )

        indices_unicos = []
        for t in tokens:
            idx = int(t)
            if idx not in indices_unicos:
                indices_unicos.append(idx)

        seleccionados = [servicios[i - 1] for i in indices_unicos]
        nombre_combinado = " + ".join(s["nombre"] for s in seleccionados)
        duracion_combinada = sum(int(s.get("duracion_min") or 30) for s in seleccionados)
        precio_combinado = sum(float(s.get("precio") or 0) for s in seleccionados)

        elegido = {
            "id": seleccionados[0]["id"],
            "ids": [s["id"] for s in seleccionados],
            "nombre": nombre_combinado,
            "duracion_min": duracion_combinada,
            "precio": precio_combinado,
        }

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
        if dia_sel.get("sin_servicio"):
            return (
                f"🚫 El *{dia_sel['nombre_dia']}* (*{dia_sel['etiqueta']}*) *no hay servicio* en *{tenant['nombre']}*.\n"
                "Por favor elige otro día de la lista (o *0* para volver al menú)."
            )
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
        horas = dia_sel.get("horas") or []
        if not cmd.isdigit() or not (1 <= int(cmd) <= len(horas)):
            return "Escribe el *número* de un horario de la lista (o *0* para volver)."

        hora_sel = horas[int(cmd) - 1]
        datos["hora_seleccionada"] = hora_sel
        _guardar_sesion(cur, telefono, tenant_id, "pidiendo_nombre_cliente", datos)

        if nombre_previo:
            return (
                f"👤 Tengo registrado tu nombre como *{nombre_previo}*.\n"
                "Responde *1* para confirmar con ese nombre, o escribe el *nombre completo* con el que deseas agendar (o *0* para volver):"
            )
        return "👤 Por favor escribe tu *nombre completo* para registrar tu turno (o *0* para volver):"

    if paso == "pidiendo_nombre_cliente":
        if cmd == "1" and nombre_previo:
            nombre_cliente = nombre_previo
        else:
            nombre_limpio = re.sub(r"\s+", " ", texto).strip()
            if len(nombre_limpio) < 2 or nombre_limpio.isdigit():
                return "Por favor escribe un *nombre válido* (ej. *Carlos Gómez*) o *0* para volver:"
            nombre_cliente = nombre_limpio[:100]

        return _registrar_cita_confirmada(cur, tenant, telefono, datos, nombre_cliente)

    if paso == "esperando_unidad_pqrs":
        datos["unidad"] = texto
        _guardar_sesion(cur, telefono, tenant_id, "esperando_desc_pqrs", datos)
        return "Describe brevemente tu solicitud, novedad o motivo de consulta:"

    if paso == "esperando_desc_pqrs":
        unidad = datos.get("unidad", "General")
        sla_estimado = "24 a 48 horas hábiles"
        cur.execute(
            """
            INSERT INTO pqrs_casos (tenant_id, telefono, unidad, descripcion, estado, tiempo_respuesta_estimado)
            VALUES (%s, %s, %s, %s, 'abierto', %s)
            RETURNING id;
            """,
            (tenant_id, telefono, unidad, texto, sla_estimado),
        )
        radicado_id = cur.fetchone()[0]
        radicado_cod = f"RAD-{radicado_id}"
        cur.execute(
            "UPDATE pqrs_casos SET numero_radicado = %s WHERE id = %s;",
            (radicado_cod, radicado_id),
        )
        _guardar_sesion(cur, telefono, tenant_id, "menu", {})
        return (
            f"✅ *Solicitud radicada con éxito*\n"
            f"• *Número de radicado:* {radicado_cod}\n"
            f"• *Referencia:* {unidad}\n"
            f"• *Estado:* Abierto\n"
            f"• *Tiempo estimado de respuesta:* {sla_estimado}\n\n"
            "Escribe *4* en el menú para consultar el estado y la respuesta cuando esté lista."
        )

    _guardar_sesion(cur, telefono, tenant_id, "menu", {})
    return _menu_principal_texto(tenant, nombre_previo)


def _enviar_mensaje_twilio_saliente(telefono_destino: str, mensaje: str, numero_origen_tenant: str = "") -> bool:
    account_sid = (os.environ.get("TWILIO_ACCOUNT_SID") or "").strip()
    auth_token = (os.environ.get("TWILIO_AUTH_TOKEN") or "").strip()
    remitente = _normalizar_numero_whatsapp(numero_origen_tenant) or _normalizar_numero_whatsapp(
        os.environ.get("TWILIO_WHATSAPP_NUMBER", "")
    )
    destino = _normalizar_numero_whatsapp(telefono_destino)

    if not account_sid or not auth_token or not remitente or not destino:
        return False

    client = TwilioClient(account_sid, auth_token)
    client.messages.create(body=mensaje, from_=remitente, to=destino)
    return True


def ejecutar_recordatorios_citas() -> dict:
    inicializar_esquema_multi()
    ahora = _ahora_local()
    enviados_24h = 0
    enviados_1h = 0
    errores = 0

    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        c.id,
                        c.tenant_id,
                        COALESCE(c.numero_turno, c.id),
                        COALESCE(c.cliente_telefono, c.cliente),
                        COALESCE(c.cliente_nombre, ''),
                        COALESCE(c.servicio_nombre, c.servicio),
                        c.hora_inicio,
                        c.hora_fin,
                        COALESCE(c.recordatorio_24h_enviado, FALSE),
                        COALESCE(c.recordatorio_1h_enviado, FALSE),
                        t.nombre,
                        COALESCE(t.numero_whatsapp, ''),
                        COALESCE(t.modo_recordatorio, '24h')
                    FROM citas c
                    JOIN tenants t ON t.id = c.tenant_id
                    WHERE c.estado IN ('agendada', 'pendiente', 'confirmada')
                      AND c.hora_inicio IS NOT NULL
                      AND c.hora_inicio > %s
                      AND c.hora_inicio <= %s
                      AND COALESCE(t.modo_recordatorio, '24h') != 'ninguno'
                    ORDER BY c.hora_inicio ASC;
                    """,
                    (ahora, ahora + timedelta(hours=25)),
                )
                pendientes = cur.fetchall()

                for (
                    cita_id,
                    tenant_id,
                    num_turno,
                    tel_cliente,
                    cli_nombre,
                    srv_nombre,
                    h_ini,
                    h_fin,
                    rec_24h,
                    rec_1h,
                    t_nombre,
                    t_wa,
                    modo_rec,
                ) in pendientes:
                    if not tel_cliente:
                        continue

                    segundos_faltantes = (h_ini - ahora).total_seconds()
                    horas_faltantes = segundos_faltantes / 3600.0
                    saludo = f"Hola *{cli_nombre}* 👋, te" if cli_nombre else "Te"
                    fecha_str = f"{etiqueta_fecha_corta(h_ini.date())} a las *{h_ini.strftime('%H:%M')}*"
                    rango_fin = f" - {h_fin.strftime('%H:%M')}" if h_fin else ""

                    debe_enviar_24h = (
                        modo_rec in ("24h", "ambos")
                        and not rec_24h
                        and 2.0 < horas_faltantes <= 24.5
                    )
                    debe_enviar_1h = (
                        modo_rec in ("1h", "ambos")
                        and not rec_1h
                        and 0.15 < horas_faltantes <= 1.25
                    )

                    if debe_enviar_24h:
                        texto_rec = (
                            f"⏰ *Recordatorio de cita — {t_nombre}*\n\n"
                            f"{saludo} recordamos que mañana tienes agendado tu *Turno #{num_turno}*:\n"
                            f"• *Servicio:* {srv_nombre}\n"
                            f"• *Fecha y hora:* {fecha_str}{rango_fin}\n\n"
                            "Si necesitas liberar este espacio, responde *CANCELAR*."
                        )
                        try:
                            if _enviar_mensaje_twilio_saliente(tel_cliente, texto_rec, t_wa):
                                cur.execute(
                                    "UPDATE citas SET recordatorio_24h_enviado = TRUE WHERE id = %s;",
                                    (cita_id,),
                                )
                                _registrar_uso_mensaje(cur, tenant_id, entrantes=0, salientes=1)
                                enviados_24h += 1
                        except Exception:
                            errores += 1

                    if debe_enviar_1h:
                        minutos_rest = max(10, int(round(segundos_faltantes / 60)))
                        texto_rec_1h = (
                            f"🔔 *Tu cita inicia pronto — {t_nombre}*\n\n"
                            f"{saludo} recordamos que en aproximadamente *{minutos_rest} minutos* comienza tu *Turno #{num_turno}*:\n"
                            f"• *Servicio:* {srv_nombre}\n"
                            f"• *Horario:* *{h_ini.strftime('%H:%M')}*{rango_fin}\n\n"
                            "¡Te esperamos!"
                        )
                        try:
                            if _enviar_mensaje_twilio_saliente(tel_cliente, texto_rec_1h, t_wa):
                                cur.execute(
                                    "UPDATE citas SET recordatorio_1h_enviado = TRUE WHERE id = %s;",
                                    (cita_id,),
                                )
                                _registrar_uso_mensaje(cur, tenant_id, entrantes=0, salientes=1)
                                enviados_1h += 1
                        except Exception:
                            errores += 1

        return {
            "ok": True,
            "hora_evaluada": ahora.strftime("%Y-%m-%d %H:%M:%S"),
            "enviados_24h": enviados_24h,
            "enviados_1h": enviados_1h,
            "errores": errores,
        }
    finally:
        conn.close()


def procesar_mensaje_whatsapp(
    telefono: str,
    cuerpo_mensaje: str,
    numero_destino_to: str = "",
    tenant_id_forzado: int = None,
) -> str:
    texto = (cuerpo_mensaje or "").strip()
    cmd = texto.lower()
    inicializar_esquema_multi()
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                if tenant_id_forzado is not None:
                    cur.execute(
                        "SELECT id, nombre, tipo_nicho, slug, numero_whatsapp, COALESCE(modo_recordatorio, '24h') FROM tenants WHERE id = %s;",
                        (int(tenant_id_forzado),),
                    )
                    r_t = cur.fetchone()
                    tenant = (
                        {
                            "id": r_t[0],
                            "nombre": r_t[1],
                            "tipo_nicho": (r_t[2] or "general").lower(),
                            "slug": r_t[3],
                            "numero_whatsapp": r_t[4] or "",
                            "modo_recordatorio": r_t[5] or "24h",
                        }
                        if r_t else obtener_tenant_activo(cur)
                    )
                else:
                    tenant = obtener_tenant_por_numero_whatsapp(cur, numero_destino_to)

                _poblar_datos_base_nicho(cur, tenant["id"], tenant["nombre"], tenant["tipo_nicho"])

                tenant_id = tenant["id"]
                _registrar_uso_mensaje(cur, tenant_id, entrantes=1, salientes=0)

                respuesta = _generar_respuesta_bot(cur, tenant, telefono, texto, cmd)
                if respuesta and respuesta.strip():
                    _registrar_uso_mensaje(cur, tenant_id, entrantes=0, salientes=1)
                return respuesta
    finally:
        conn.close()


def _ver_citas_activas(cur, telefono: str, tenant_id: int) -> str:
    cond_citas = _condicion_cuenta(cur, "citas")
    cur.execute(
        f"""
        SELECT COALESCE(numero_turno, id), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, estado, cliente_nombre
        FROM citas
        WHERE {cond_citas}
          AND COALESCE(cliente_telefono, cliente) = %s
          AND estado NOT IN ('cancelada', 'no_asistio')
        ORDER BY COALESCE(numero_turno, id) DESC
        LIMIT 5;
        """,
        _params_cuenta(cur, "citas", tenant_id) + (telefono,),
    )
    rows = cur.fetchall()
    if not rows:
        return "No tienes turnos activos en este momento. Escribe *1* para agendar."
    lineas = ["📌 *Tus turnos activos:*\n"]
    for n_turno, serv, h_ini, h_fin, est, cli_nom in rows:
        fin_str = h_fin.strftime("%H:%M") if h_fin else ""
        ini_str = h_ini.strftime("%Y-%m-%d %H:%M") if h_ini else ""
        nom_txt = f" ({cli_nom})" if cli_nom else ""
        lineas.append(f"• *Turno #{n_turno}*{nom_txt} {serv} — {ini_str}{' - ' + fin_str if fin_str else ''} ({est})")
    return "\n".join(lineas)


def _ver_pqrs(cur, telefono: str, tenant_id: int) -> str:
    cur.execute(
        """
        SELECT id,
               COALESCE(NULLIF(numero_radicado, ''), 'RAD-' || id::text),
               unidad,
               descripcion,
               estado,
               COALESCE(tiempo_respuesta_estimado, '24 a 48 horas hábiles'),
               COALESCE(respuesta_negocio, '')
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
    for _, rad_cod, uni, desc, est, sla, resp_neg in rows:
        linea = (
            f"• *{rad_cod}* ({uni}) — Estado: *{est}*\n"
            f"  Motivo: {desc[:60]}\n"
            f"  Tiempo estimado de respuesta: {sla}"
        )
        if resp_neg.strip():
            linea += f"\n  💬 *Respuesta del negocio:* {resp_neg}"
        else:
            linea += "\n  💬 *Respuesta:* Pendiente de respuesta"
        lineas.append(linea)
    return "\n\n".join(lineas)


def _cancelar_ultima_cita(cur, telefono: str, tenant_id: int) -> str:
    cond_citas = _condicion_cuenta(cur, "citas")
    cur.execute(
        f"""
        SELECT id, COALESCE(numero_turno, id), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin
        FROM citas
        WHERE {cond_citas}
          AND COALESCE(cliente_telefono, cliente) = %s
          AND estado NOT IN ('cancelada', 'no_asistio')
        ORDER BY COALESCE(numero_turno, id) DESC, id DESC
        LIMIT 1;
        """,
        _params_cuenta(cur, "citas", tenant_id) + (telefono,),
    )
    row = cur.fetchone()
    if not row:
        return "No encontré un turno activo para cancelar. Escribe *MENU* para volver."

    cita_id, n_turno, serv, h_ini, h_fin = row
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
        f"❌ *Turno #{n_turno} cancelado*\n"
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
                SELECT id,
                       COALESCE(NULLIF(numero_radicado, ''), 'RAD-' || id::text),
                       telefono,
                       unidad,
                       descripcion,
                       estado,
                       COALESCE(tiempo_respuesta_estimado, '24 a 48 horas hábiles'),
                       COALESCE(respuesta_negocio, ''),
                       creado_en,
                       cerrado_en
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
                    "radicado": r[1],
                    "telefono": r[2],
                    "unidad": r[3],
                    "descripcion": r[4],
                    "estado": r[5],
                    "tiempo_estimado": r[6],
                    "respuesta_negocio": r[7],
                    "fecha": r[8].strftime("%Y-%m-%d %H:%M") if r[8] else "",
                    "cerrado_en": r[9].strftime("%Y-%m-%d %H:%M") if r[9] else "",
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
            hoy_loc = _ahora_local().date()

            cur.execute(
                f"""
                SELECT
                    TO_CHAR(gs.dia, 'DD Mon') AS etiqueta,
                    COUNT(c.id) AS total_citas,
                    COALESCE(SUM(CASE WHEN c.pagado = TRUE OR c.estado = 'completada' THEN COALESCE(c.monto, c.precio, 0) ELSE 0 END), 0) AS ingresos_cobrados,
                    COALESCE(SUM(COALESCE(c.monto, c.precio, 0)), 0) AS ingresos_agendados
                FROM generate_series(%s::date - INTERVAL '13 days', %s::date, INTERVAL '1 day') AS gs(dia)
                LEFT JOIN citas c
                    ON {cond_c}
                   AND DATE(COALESCE(c.hora_inicio, CURRENT_TIMESTAMP)) = DATE(gs.dia)
                   AND c.estado NOT IN ('cancelada', 'no_asistio')
                GROUP BY gs.dia
                ORDER BY gs.dia ASC;
                """,
                (hoy_loc, hoy_loc) + p_c,
            )
            filas_dias = cur.fetchall()
            dias_labels = [r[0] for r in filas_dias]
            dias_citas = [int(r[1]) for r in filas_dias]
            dias_cobrados = [float(r[2]) for r in filas_dias]
            dias_agendados = [float(r[3]) for r in filas_dias]
            dias_ingresos = dias_cobrados if sum(dias_cobrados) > 0 else dias_agendados

            cur.execute(
                f"""
                SELECT
                    TO_CHAR(gs.mes, 'Mon YYYY') AS etiqueta,
                    COUNT(c.id) AS total_citas,
                    COALESCE(SUM(CASE WHEN c.pagado = TRUE OR c.estado = 'completada' THEN COALESCE(c.monto, c.precio, 0) ELSE 0 END), 0) AS ingresos_cobrados,
                    COALESCE(SUM(COALESCE(c.monto, c.precio, 0)), 0) AS ingresos_agendados
                FROM generate_series(
                    DATE_TRUNC('month', %s::date) - INTERVAL '5 months',
                    DATE_TRUNC('month', %s::date),
                    INTERVAL '1 month'
                ) AS gs(mes)
                LEFT JOIN citas c
                    ON {cond_c}
                   AND DATE_TRUNC('month', COALESCE(c.hora_inicio, CURRENT_TIMESTAMP)) = gs.mes
                   AND c.estado NOT IN ('cancelada', 'no_asistio')
                GROUP BY gs.mes
                ORDER BY gs.mes ASC;
                """,
                (hoy_loc, hoy_loc) + p_c,
            )
            filas_meses = cur.fetchall()
            meses_labels = [r[0] for r in filas_meses]
            meses_citas = [int(r[1]) for r in filas_meses]
            meses_cobrados = [float(r[2]) for r in filas_meses]
            meses_agendados = [float(r[3]) for r in filas_meses]
            meses_ingresos = meses_cobrados if sum(meses_cobrados) > 0 else meses_agendados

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
            mes_actual = _periodo_actual_str()
            hoy_loc = _ahora_local().date()
            cur.execute(
                """
                SELECT id, nombre, tipo_nicho, demo_activo, slug, numero_whatsapp, COALESCE(modo_recordatorio, '24h')
                FROM tenants
                ORDER BY id ASC;
                """
            )
            tenants = []
            for r in cur.fetchall():
                uso_t = _resumen_uso_mensual(cur, r[0], mes_actual)
                dias_desc_t = _obtener_dias_descanso_nicho(cur, r[0])
                modo_r = r[6] or "24h"
                tenants.append({
                    "id": r[0],
                    "nombre": r[1],
                    "tipo_nicho": r[2],
                    "demo_activo": bool(r[3]),
                    "slug": r[4],
                    "numero_whatsapp": r[5] or "",
                    "modo_recordatorio": modo_r,
                    "modo_recordatorio_txt": MODOS_RECORDATORIO_VALIDOS.get(modo_r, "1 día antes (24 h)"),
                    "dias_descanso_txt": _formatear_dias_descanso(dias_desc_t),
                    "uso_sms": uso_t,
                })

            uso_actual = _resumen_uso_mensual(cur, tenant_id, mes_actual)
            dias_desc_actual = _obtener_dias_descanso_nicho(cur, tenant_id)
            servicios_nicho = _listar_todos_servicios_panel(cur, tenant_id)

            cols_citas = _cols_tabla(cur, "citas")
            tiene_fecha = "fecha" in cols_citas
            cond_citas = _condicion_cuenta(cur, "citas")
            p_citas = _params_cuenta(cur, "citas", tenant_id)

            cur.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN DATE(COALESCE(hora_inicio, CURRENT_TIMESTAMP)) = %s AND estado != 'cancelada' AND (pagado = TRUE OR estado = 'completada') THEN COALESCE(monto, precio, 0) ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN DATE(COALESCE(hora_inicio, CURRENT_TIMESTAMP)) = %s AND estado != 'cancelada' AND pagado = FALSE AND estado != 'completada' THEN COALESCE(monto, precio, 0) ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN estado != 'cancelada' AND (pagado = TRUE OR estado = 'completada') THEN COALESCE(monto, precio, 0) ELSE 0 END), 0)
                FROM citas
                WHERE {cond_citas};
                """,
                (hoy_loc, hoy_loc) + p_citas,
            )
            fin = cur.fetchone() or (0, 0, 0)

            cur.execute(
                f"""
                SELECT id, COALESCE(numero_turno, id), COALESCE(cliente_telefono, cliente), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, duracion_total_min, estado, reflejado_en_chat, cliente_nombre
                FROM citas
                WHERE {cond_citas} AND estado = 'cancelada' AND alerta_cancelacion = TRUE
                ORDER BY COALESCE(numero_turno, id) DESC, id DESC
                LIMIT 10;
                """,
                p_citas,
            )
            alertas = [
                {
                    "id": r[0],
                    "numero_turno": r[1],
                    "telefono": r[2],
                    "servicio": r[3],
                    "inicio": r[4].strftime("%Y-%m-%d %H:%M") if r[4] else "",
                    "fin": r[5].strftime("%H:%M") if r[5] else "",
                    "duracion": r[6] or 30,
                    "estado": r[7],
                    "en_chat": bool(r[8]),
                    "cliente_nombre": r[9] or "",
                }
                for r in cur.fetchall()
            ]

            sel_fecha = ", fecha" if tiene_fecha else ""
            cur.execute(
                f"""
                SELECT id, COALESCE(numero_turno, id), COALESCE(cliente_telefono, cliente), COALESCE(servicio_nombre, servicio), hora_inicio, hora_fin, duracion_total_min, estado, COALESCE(monto, precio, 0), (pagado OR estado = 'completada'), cliente_nombre, COALESCE(recordatorio_24h_enviado, FALSE), COALESCE(recordatorio_1h_enviado, FALSE){sel_fecha}
                FROM citas
                WHERE {cond_citas}
                ORDER BY COALESCE(numero_turno, id) DESC, id DESC
                LIMIT 25;
                """,
                p_citas,
            )
            citas = []
            for r in cur.fetchall():
                if r[4]:
                    inicio_txt = r[4].strftime("%Y-%m-%d %H:%M")
                elif tiene_fecha and len(r) > 13 and r[13]:
                    inicio_txt = str(r[13])
                else:
                    inicio_txt = ""

                citas.append({
                    "id": r[0],
                    "numero_turno": r[1],
                    "telefono": r[2],
                    "servicio": r[3],
                    "inicio": inicio_txt,
                    "fin": r[5].strftime("%H:%M") if r[5] else "",
                    "duracion": r[6] or 30,
                    "estado": r[7],
                    "monto": float(r[8] or 0),
                    "pagado": bool(r[9]),
                    "cliente_nombre": r[10] or "",
                    "rec_24h": bool(r[11]),
                    "rec_1h": bool(r[12]),
                })

            return {
                "tenants": tenants,
                "uso_sms": uso_actual,
                "dias_descanso_txt": _formatear_dias_descanso(dias_desc_actual),
                "servicios": servicios_nicho,
                "cobrado_hoy": float(fin[0] or 0),
                "por_cobrar_hoy": float(fin[1] or 0),
                "total_acumulado": float(fin[2] or 0),
                "alertas_cancelacion": alertas,
                "citas": citas,
            }
    finally:
        conn.close()


def _renderizar_crm_nicho(
    tenant: dict,
    datos: dict,
    bi: dict,
    pqrs_lista: list,
    modo_demo_selector: bool = False,
    msg_clave_ok: str = None,
    msg_clave_err: str = None,
    url_panel_propio: str = None,
):
    url_logout = url_for("multi_bp.ruta_logout_negocio")
    url_actualizar = url_panel_propio or (
        url_for("multi_bp.ruta_panel_demo") if modo_demo_selector else url_for("multi_bp.ruta_acceso_por_nombre_y_clave")
    )
    modo_rec_actual = tenant.get("modo_recordatorio") or "24h"
    ocultar_pqrs = _ocultar_pqrs_por_nicho(tenant)

    html = """
    <!doctype html>
    <html lang="es">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>CRM · {{ tenant.nombre }}</title>
      <script src="https://cdn.tailwindcss.com"></script>
      <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    </head>
    <body class="bg-slate-100 text-slate-800 antialiased">
      <header class="bg-gradient-to-r from-slate-950 via-slate-900 to-indigo-950 text-white shadow-lg border-b border-slate-800">
        <div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <span class="text-xs uppercase tracking-wider text-emerald-400 font-semibold">Espacio Independiente del Negocio</span>
            <h1 class="text-xl font-bold flex flex-wrap items-center gap-2 mt-0.5">
              {{ tenant.nombre }}
              <span class="text-xs px-2.5 py-0.5 rounded-full bg-indigo-500/20 border border-indigo-400/30 text-indigo-200">
                Nicho #{{ tenant.id }}
              </span>
              {% if tenant.numero_whatsapp %}
              <span class="text-xs px-2.5 py-0.5 rounded-full bg-emerald-500/20 border border-emerald-400/30 text-emerald-200 font-mono">
                {{ tenant.numero_whatsapp }}
              </span>
              {% endif %}
            </h1>
            <p class="text-xs text-slate-300 mt-1">
              Días sin servicio: <span class="font-semibold text-amber-300">{{ datos.dias_descanso_txt }}</span> ·
              Recordatorios: <span class="font-semibold text-sky-300">{{ modos_rec[modo_rec_actual] }}</span>
            </p>
          </div>

          {% if modo_demo_selector %}
          <div class="flex flex-wrap items-center gap-2">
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
            <a href="{{ url_actualizar }}" class="bg-white/10 hover:bg-white/20 text-white text-xs font-semibold px-3 py-2 rounded-xl transition">
              ↻ Actualizar
            </a>
          </div>
          {% else %}
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-xs text-slate-300 bg-white/10 px-3 py-1.5 rounded-xl border border-white/10">
              Historial protegido · {{ tenant.nombre }}
            </span>
            <a href="{{ url_actualizar }}" class="bg-white/10 hover:bg-white/20 text-white text-xs font-semibold px-3 py-1.5 rounded-xl transition">
              ↻ Actualizar
            </a>
            <a href="{{ url_logout }}" class="bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold px-3 py-1.5 rounded-xl transition">
              Cerrar sesión
            </a>
          </div>
          {% endif %}
        </div>
      </header>

      <main class="max-w-5xl mx-auto px-4 py-6 space-y-6">
        {% if msg_clave_ok %}
          <div class="bg-emerald-50 border border-emerald-200 text-emerald-800 text-sm rounded-2xl px-4 py-3 font-medium">
            ✅ {{ msg_clave_ok }}
          </div>
        {% endif %}
        {% if msg_clave_err %}
          <div class="bg-rose-50 border border-rose-200 text-rose-800 text-sm rounded-2xl px-4 py-3 font-medium">
            ⚠️ {{ msg_clave_err }}
          </div>
        {% endif %}

        {% if datos.uso_sms.estado == 'margen_alerta' %}
          <div class="bg-amber-50 border border-amber-300 text-amber-900 text-sm rounded-2xl px-4 py-3 font-medium">
            ⚠️ Margen de seguridad alcanzado ({{ datos.uso_sms.total }} / {{ datos.uso_sms.tope_mensual }} mensajes en {{ datos.uso_sms.periodo_mes }}). Quedan {{ datos.uso_sms.restantes_tope }} mensajes del tope mensual.
          </div>
        {% elif datos.uso_sms.estado == 'tope_superado' %}
          <div class="bg-rose-50 border border-rose-300 text-rose-900 text-sm rounded-2xl px-4 py-3 font-medium">
            🛑 Tope mensual de {{ datos.uso_sms.tope_mensual }} mensajes superado ({{ datos.uso_sms.total }} en {{ datos.uso_sms.periodo_mes }}, excedentes: {{ datos.uso_sms.excedentes }}).
          </div>
        {% endif %}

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
            <p class="text-xs font-semibold text-slate-500 uppercase">Mensajes Mes ({{ datos.uso_sms.periodo_mes }})</p>
            <p class="text-2xl font-extrabold {% if datos.uso_sms.estado == 'tope_superado' %}text-rose-600{% elif datos.uso_sms.estado == 'margen_alerta' %}text-amber-600{% else %}text-slate-800{% endif %} mt-1">
              {{ datos.uso_sms.total }} / {{ datos.uso_sms.tope_mensual }}
            </p>
            <p class="text-xs text-slate-400 mt-1">
              In: {{ datos.uso_sms.entrantes }} · Out: {{ datos.uso_sms.salientes }} · Margen: {{ datos.uso_sms.umbral_margen }}
            </p>
          </div>
        </section>

        <section class="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200/80">
            <div class="flex items-center justify-between mb-3">
              <div>
                <h2 class="font-bold text-slate-800 text-sm">📊 Comportamiento Diario (14 días)</h2>
                <p class="text-xs text-slate-400">Registros vs. ingresos de {{ tenant.nombre }}</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full font-semibold {{ 'bg-emerald-100 text-emerald-700' if bi.var_citas_pct >= 0 else 'bg-rose-100 text-rose-700' }}">
                {{ '▲ +' if bi.var_citas_pct >= 0 else '▼ ' }}{{ bi.var_citas_pct }}% mes
              </span>
            </div>
            <div class="h-56 relative"><canvas id="chartDias"></canvas></div>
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
            <div class="h-56 relative"><canvas id="chartMeses"></canvas></div>
          </div>
        </section>

        {% if datos.alertas_cancelacion %}
        <section class="bg-rose-50 border border-rose-200 rounded-2xl p-4 shadow-sm">
          <div class="flex items-center justify-between mb-3">
            <h2 class="text-sm font-bold text-rose-800">🔔 Alertas de cancelación recientes</h2>
            <form action="/admin/cita-accion" method="POST">
              <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
              <input type="hidden" name="origen" value="{{ 'demo' if modo_demo_selector else 'negocio' }}">
              <input type="hidden" name="return_url" value="{{ url_actualizar }}">
              <input type="hidden" name="cita_id" value="0">
              <input type="hidden" name="accion" value="limpiar_alertas">
              <button type="submit" class="text-xs bg-rose-600 hover:bg-rose-700 text-white px-3 py-1 rounded-lg font-medium transition">Marcar vistas</button>
            </form>
          </div>
          <div class="space-y-2">
            {% for a in datos.alertas_cancelacion %}
            <div class="bg-white/90 rounded-xl px-3 py-2 flex flex-wrap items-center justify-between text-xs border border-rose-100">
              <div>
                <span class="font-bold text-rose-700">Turno #{{ a.numero_turno }}</span> ·
                {% if a.cliente_nombre %}<span class="font-semibold text-slate-800">{{ a.cliente_nombre }}</span> · {% endif %}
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
            <span class="text-xs text-slate-400">Secuencia independiente de {{ tenant.nombre }}</span>
          </div>
          <div class="divide-y divide-slate-100">
            {% for c in datos.citas %}
            <div class="p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 hover:bg-slate-50 transition">
              <div class="space-y-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-xs font-bold text-slate-500">Turno #{{ c.numero_turno }}</span>
                  {% if c.cliente_nombre %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-800 font-semibold">👤 {{ c.cliente_nombre }}</span>
                  {% endif %}
                  <span class="font-bold text-slate-900">{{ c.servicio }}</span>
                  <span class="text-xs px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 font-semibold">{{ c.duracion }} min</span>
                  {% if c.estado == 'cancelada' %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-rose-100 text-rose-700 font-semibold">Cancelada</span>
                  {% elif c.pagado %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 font-semibold">Pagado</span>
                  {% else %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-700 font-semibold">Por cobrar</span>
                  {% endif %}
                  {% if c.rec_24h %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-sky-100 text-sky-700 font-medium">⏰ Rec. 24h</span>
                  {% endif %}
                  {% if c.rec_1h %}
                    <span class="text-xs px-2 py-0.5 rounded-full bg-sky-100 text-sky-700 font-medium">🔔 Rec. 1h</span>
                  {% endif %}
                </div>
                <p class="text-xs text-slate-500">🕒 {{ c.inicio }}{% if c.fin %} - {{ c.fin }}{% endif %} · 📱 {{ c.telefono }} · 💵 ${{ "{:,.0f}".format(c.monto) }}</p>
              </div>
              {% if c.estado != 'cancelada' %}
              <div class="flex items-center gap-2">
                {% if not c.pagado %}
                <form action="/admin/cita-accion" method="POST">
                  <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                  <input type="hidden" name="origen" value="{{ 'demo' if modo_demo_selector else 'negocio' }}">
                  <input type="hidden" name="return_url" value="{{ url_actualizar }}">
                  <input type="hidden" name="cita_id" value="{{ c.id }}">
                  <input type="hidden" name="accion" value="pagar">
                  <button type="submit" class="text-xs bg-emerald-600 hover:bg-emerald-700 text-white px-3 py-1.5 rounded-lg font-medium transition">Cobrar</button>
                </form>
                {% endif %}
                <form action="/admin/cita-accion" method="POST">
                  <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                  <input type="hidden" name="origen" value="{{ 'demo' if modo_demo_selector else 'negocio' }}">
                  <input type="hidden" name="return_url" value="{{ url_actualizar }}">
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

        {% if not ocultar_pqrs %}
        <section class="bg-white rounded-2xl shadow-sm border border-slate-200/80 overflow-hidden">
          <div class="px-5 py-4 border-b border-slate-100">
            <h2 class="font-bold text-slate-800">📝 Solicitudes y Radicados (PQRS)</h2>
          </div>
          <div class="divide-y divide-slate-100">
            {% for p in pqrs_lista %}
            <div class="p-4 flex flex-col gap-3">
              <div class="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                <div class="space-y-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="text-xs font-bold text-indigo-600">{{ p.radicado }}</span>
                    <span class="text-xs font-semibold text-slate-700">· {{ p.unidad }}</span>
                    <span class="text-xs px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 font-medium">
                      ⏱ Respuesta estimada: {{ p.tiempo_estimado }}
                    </span>
                  </div>
                  <p class="text-sm text-slate-800">{{ p.descripcion }}</p>
                  <p class="text-xs text-slate-400">
                    {{ p.fecha }} · {{ p.telefono }}
                    {% if p.cerrado_en %} · Cerrado: {{ p.cerrado_en }}{% endif %}
                  </p>
                  {% if p.respuesta_negocio %}
                  <p class="text-xs bg-emerald-50 border border-emerald-200 text-emerald-900 rounded-xl px-3 py-2 mt-1">
                    <span class="font-semibold">Respuesta enviada al cliente:</span> {{ p.respuesta_negocio }}
                  </p>
                  {% endif %}
                </div>
                <span class="self-start text-xs px-2.5 py-1 rounded-full {% if p.estado == 'cerrado' %}bg-slate-200 text-slate-700{% elif p.estado == 'respondido' %}bg-emerald-100 text-emerald-800{% else %}bg-indigo-50 text-indigo-700{% endif %} font-semibold uppercase">
                  {{ p.estado }}
                </span>
              </div>

              {% if not modo_demo_selector and p.estado != 'cerrado' %}
              <form action="/negocio/pqrs" method="POST" class="flex flex-col sm:flex-row gap-2">
                <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                <input type="hidden" name="pqrs_id" value="{{ p.id }}">
                <input type="text" name="respuesta_negocio" value="{{ p.respuesta_negocio }}"
                  placeholder="Escribe la respuesta para el cliente (visible al consultar su radicado)..."
                  class="flex-1 bg-white border border-slate-300 rounded-xl px-3 py-1.5 text-xs text-slate-900">
                <button type="submit" name="accion_pqrs" value="responder"
                  class="bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold px-3.5 py-1.5 rounded-xl transition shrink-0">
                  Guardar respuesta
                </button>
                <button type="submit" name="accion_pqrs" value="cerrar"
                  class="bg-slate-900 hover:bg-emerald-700 text-white text-xs font-semibold px-3.5 py-1.5 rounded-xl transition shrink-0">
                  Cerrar radicado
                </button>
              </form>
              {% endif %}
            </div>
            {% else %}
            <div class="p-6 text-center text-sm text-slate-400">No hay solicitudes radicadas en esta cuenta todavía.</div>
            {% endfor %}
          </div>
        </section>
        {% endif %}

        {% if not modo_demo_selector %}
        <section class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200/80 space-y-5">
          <div>
            <h2 class="font-bold text-slate-800 text-sm">✂️ Servicios, Precios y Duraciones</h2>
            <p class="text-xs text-slate-500">Agrega, edita o elimina servicios, precios y minutos de atención solo para {{ tenant.nombre }}.</p>
          </div>

          <form action="/negocio/servicios" method="POST" class="grid grid-cols-1 sm:grid-cols-4 gap-3 items-end pb-4 border-b border-slate-100">
            <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
            <input type="hidden" name="accion_srv" value="crear">
            <div class="sm:col-span-2">
              <label class="block text-xs font-semibold text-slate-600 mb-1">Nuevo servicio</label>
              <input type="text" name="nombre" required placeholder="Ej. Limpieza facial profunda"
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm text-slate-900">
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Duración (min)</label>
              <input type="number" name="duracion_min" value="45" min="5" step="5" required
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm text-slate-900">
            </div>
            <div class="flex gap-2">
              <div class="flex-1">
                <label class="block text-xs font-semibold text-slate-600 mb-1">Precio ($)</label>
                <input type="number" name="precio" value="50000" min="0" step="1000" required
                  class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm text-slate-900">
              </div>
              <button type="submit" class="self-end bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-semibold px-4 py-2 rounded-xl transition shrink-0">
                Agregar
              </button>
            </div>
          </form>

          <div class="space-y-2.5">
            {% for srv in datos.servicios %}
            <div class="grid grid-cols-1 md:grid-cols-12 gap-2 items-center bg-slate-50 border border-slate-200/80 rounded-xl p-3">
              <form action="/negocio/servicios" method="POST" class="md:col-span-10 grid grid-cols-1 md:grid-cols-10 gap-2 items-center">
                <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                <input type="hidden" name="accion_srv" value="actualizar">
                <input type="hidden" name="servicio_id" value="{{ srv.id }}">
                <div class="md:col-span-5">
                  <input type="text" name="nombre" value="{{ srv.nombre }}" required
                    class="w-full bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-semibold text-slate-900">
                </div>
                <div class="md:col-span-2">
                  <input type="number" name="duracion_min" value="{{ srv.duracion_min }}" min="5" step="5" required
                    class="w-full bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs text-slate-900">
                </div>
                <div class="md:col-span-2">
                  <input type="number" name="precio" value="{{ srv.precio|int }}" min="0" step="1000" required
                    class="w-full bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs text-slate-900">
                </div>
                <div class="md:col-span-1 flex items-center gap-1">
                  <input type="checkbox" name="activo" value="1" {% if srv.activo %}checked{% endif %} class="rounded">
                  <span class="text-xs text-slate-600">Activo</span>
                </div>
              </form>
              <div class="md:col-span-2 flex items-center justify-end gap-1.5">
                <button type="button" onclick="this.closest('.grid').querySelector('form').submit()"
                  class="flex-1 bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg transition">
                  Guardar
                </button>
                <form action="/negocio/servicios" method="POST" onsubmit="return confirm('¿Eliminar este servicio?');">
                  <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
                  <input type="hidden" name="accion_srv" value="eliminar">
                  <input type="hidden" name="servicio_id" value="{{ srv.id }}">
                  <button type="submit"
                    class="bg-rose-100 hover:bg-rose-600 hover:text-white text-rose-700 text-xs font-semibold px-2.5 py-1.5 rounded-lg transition">
                    Eliminar
                  </button>
                </form>
              </div>
            </div>
            {% else %}
            <p class="text-xs text-slate-400">No hay servicios registrados en este negocio.</p>
            {% endfor %}
          </div>
        </section>

        <section class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200/80 space-y-5">
          <div>
            <h2 class="font-bold text-slate-800 text-sm">⚙️ Personalización, Recordatorios y Seguridad</h2>
            <p class="text-xs text-slate-500">Configura el nombre visible de tu negocio, cuándo enviar recordatorios automáticos por WhatsApp o cambia tu contraseña.</p>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pb-4 border-b border-slate-100">
            <form action="/negocio/personalizar" method="POST" class="flex flex-col sm:flex-row gap-2 items-end">
              <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
              <div class="w-full">
                <label class="block text-xs font-semibold text-slate-600 mb-1">Nombre del negocio</label>
                <input type="text" name="nuevo_nombre" value="{{ tenant.nombre }}" minlength="2" required
                  class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm text-slate-900">
              </div>
              <button type="submit" class="w-full sm:w-auto shrink-0 bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-semibold px-4 py-2 rounded-xl transition">
                Guardar nombre
              </button>
            </form>

            <form action="/negocio/recordatorios" method="POST" class="flex flex-col sm:flex-row gap-2 items-end">
              <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
              <div class="w-full">
                <label class="block text-xs font-semibold text-slate-600 mb-1">⏰ Recordatorio automático de citas</label>
                <select name="modo_recordatorio" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm text-slate-900 bg-white">
                  {% for k_rec, v_rec in modos_rec.items() %}
                    <option value="{{ k_rec }}" {% if modo_rec_actual == k_rec %}selected{% endif %}>{{ v_rec }}</option>
                  {% endfor %}
                </select>
              </div>
              <button type="submit" class="w-full sm:w-auto shrink-0 bg-sky-600 hover:bg-sky-700 text-white text-sm font-semibold px-4 py-2 rounded-xl transition">
                Guardar regla
              </button>
            </form>
          </div>

          <form action="/negocio/cambiar-clave" method="POST" class="grid grid-cols-1 sm:grid-cols-4 gap-3 items-end">
            <input type="hidden" name="tenant_id" value="{{ tenant.id }}">
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Contraseña actual</label>
              <input type="password" name="clave_actual" required
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm">
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Nueva contraseña</label>
              <input type="password" name="clave_nueva" minlength="4" required
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm">
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Confirmar nueva</label>
              <input type="password" name="clave_confirmar" minlength="4" required
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm">
            </div>
            <div>
              <button type="submit" class="w-full bg-slate-900 hover:bg-slate-800 text-white text-sm font-semibold px-4 py-2 rounded-xl transition">
                Guardar nueva clave
              </button>
            </div>
          </form>
        </section>
        {% endif %}
      </main>

      <script>
        (function() {
          const biData = {{ bi | tojson }};
          if (typeof Chart !== "undefined") {
            const ctxDias = document.getElementById('chartDias');
            if (ctxDias) {
              new Chart(ctxDias, {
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
            }

            const ctxMeses = document.getElementById('chartMeses');
            if (ctxMeses) {
              new Chart(ctxMeses, {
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
            }
          }

          const SCROLL_KEY = "crm_scroll_{{ tenant.id }}_{{ 'demo' if modo_demo_selector else 'negocio' }}";
          const savedScroll = sessionStorage.getItem(SCROLL_KEY);
          if (savedScroll !== null) {
            window.scrollTo({ top: parseInt(savedScroll, 10) || 0, behavior: "instant" });
            sessionStorage.removeItem(SCROLL_KEY);
          }

          let ultimaInteraccion = Date.now();
          const marcarActividad = () => { ultimaInteraccion = Date.now(); };
          ["scroll", "touchstart", "click", "keydown"].forEach((ev) => {
            window.addEventListener(ev, marcarActividad, { passive: true });
          });

          setInterval(() => {
            const el = document.activeElement;
            const escribiendo = el && (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA');
            const inactivoHacePoco = (Date.now() - ultimaInteraccion) < 30000;
            if (!escribiendo && !inactivoHacePoco && !document.hidden && document.hasFocus()) {
              sessionStorage.setItem(SCROLL_KEY, String(window.scrollY || 0));
              window.location.href = "{{ url_actualizar }}";
            }
          }, 60000);
        })();
      </script>
    </body>
    </html>
    """
    return _sin_cache(
        make_response(
            render_template_string(
                html,
                tenant=tenant,
                datos=datos,
                bi=bi,
                pqrs_lista=pqrs_lista,
                modo_demo_selector=modo_demo_selector,
                msg_clave_ok=msg_clave_ok,
                msg_clave_err=msg_clave_err,
                url_logout=url_logout,
                url_actualizar=url_actualizar,
                modos_rec=MODOS_RECORDATORIO_VALIDOS,
                modo_rec_actual=modo_rec_actual,
                ocultar_pqrs=ocultar_pqrs,
            )
        )
    )


def _renderizar_tarjeta_acceso_negocio(error_msg: str = None, modo_registro: bool = False, info_msg: str = None):
    html = """
    <!doctype html>
    <html lang="es">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Acceso al Panel del Negocio</title>
      <script src="https://cdn.tailwindcss.com"></script>
    </head>
    <body class="bg-slate-200/70 min-h-screen flex items-center justify-center p-4">
      <div class="bg-white rounded-2xl p-6 w-full max-w-sm shadow-md border border-slate-200 space-y-4">
        <h1 class="text-xl font-bold text-slate-900 flex items-center gap-2">
          <span>🔒</span>
          <span>{{ "Registrar nuevo negocio" if modo_registro else "Acceso al Panel del Negocio" }}</span>
        </h1>

        {% if error_msg %}
          <div class="bg-rose-50 border border-rose-200 text-rose-700 text-xs rounded-lg px-3 py-2">
            {{ error_msg }}
          </div>
        {% endif %}

        {% if info_msg %}
          <div class="bg-emerald-50 border border-emerald-200 text-emerald-700 text-xs rounded-lg px-3 py-2">
            {{ info_msg }}
          </div>
        {% endif %}

        {% if modo_registro %}
          <form method="POST" class="space-y-3">
            <input type="hidden" name="accion_form" value="registrar">
            <div>
              <label class="block text-sm font-medium text-slate-800 mb-1">Usuario / Negocio:</label>
              <input type="text" name="usuario_negocio" required autofocus placeholder="Ej. Colegio San José"
                class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-900 focus:outline-none focus:border-blue-600">
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-800 mb-1">Tipo de negocio:</label>
              <select name="tipo_nicho"
                class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-900 bg-white focus:outline-none focus:border-blue-600">
                <option value="educacion">Colegio / Universidad / Educación</option>
                <option value="odontologia">Clínica Odontológica / Salud</option>
                <option value="salon">Salón / Peinados</option>
                <option value="canino">Estética Canina</option>
                <option value="conjunto">Conjunto / Administración</option>
                <option value="general">General</option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-800 mb-1">Contraseña:</label>
              <input type="password" name="contrasena" minlength="4" required
                class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-900 focus:outline-none focus:border-blue-600">
            </div>
            <button type="submit" class="bg-blue-600 hover:bg-blue-700 text-white font-medium text-sm px-4 py-2.5 rounded-lg transition">
              Crear y Entrar al Panel
            </button>
          </form>
          <div class="pt-1">
            <a href="/negocio" class="text-sm text-blue-600 hover:underline font-medium">Volver a iniciar sesión</a>
          </div>
        {% else %}
          <form method="POST" class="space-y-3">
            <input type="hidden" name="accion_form" value="login">
            <div>
              <label class="block text-sm font-medium text-slate-800 mb-1">Usuario / Negocio:</label>
              <input type="text" name="usuario_negocio" required autofocus
                class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-900 focus:outline-none focus:border-blue-600">
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-800 mb-1">Contraseña:</label>
              <input type="password" name="contrasena" required
                class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-900 focus:outline-none focus:border-blue-600">
            </div>
            <button type="submit" class="bg-blue-600 hover:bg-blue-700 text-white font-medium text-sm px-4 py-2.5 rounded-lg transition">
              Entrar al Panel
            </button>
          </form>
          <div class="pt-1">
            <a href="/negocio?registrar=1" class="text-sm text-blue-600 hover:underline font-medium">Registrar nuevo negocio</a>
          </div>
        {% endif %}
      </div>
    </body>
    </html>
    """
    return _sin_cache(
        make_response(
            render_template_string(html, error_msg=error_msg, modo_registro=modo_registro, info_msg=info_msg)
        )
    )


@multi_bp.route("/negocio/logout", methods=["GET", "POST"])
def ruta_logout_negocio():
    resp = _sin_cache(redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave", logout="1")))
    _borrar_cookie_segura(resp, "nicho_sesion_id")
    for cookie_nombre in list(request.cookies.keys()):
        if cookie_nombre.startswith("nicho_auth_"):
            _borrar_cookie_segura(resp, cookie_nombre)
    return resp


@multi_bp.route("/negocio/servicios", methods=["POST"])
def ruta_servicios_negocio():
    inicializar_esquema_multi()
    nicho_actual = _obtener_nicho_autenticado_actual()
    if not nicho_actual:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    tenant_id_raw = (request.form.get("tenant_id") or "").strip()
    if tenant_id_raw and tenant_id_raw.isdigit() and int(tenant_id_raw) != int(nicho_actual["id"]):
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    accion_srv = (request.form.get("accion_srv") or "").strip()
    nombre_srv = (request.form.get("nombre") or "").strip()
    duracion_raw = (request.form.get("duracion_min") or "30").strip()
    precio_raw = (request.form.get("precio") or "0").strip()

    try:
        duracion_val = int(float(duracion_raw))
    except ValueError:
        duracion_val = 30
    try:
        precio_val = float(precio_raw)
    except ValueError:
        precio_val = 0.0

    if accion_srv == "crear":
        ok, msg = crear_servicio_nicho(nicho_actual["id"], nombre_srv, duracion_val, precio_val)
    elif accion_srv == "actualizar":
        srv_id_raw = (request.form.get("servicio_id") or "").strip()
        activo_val = request.form.get("activo") == "1"
        if not srv_id_raw.isdigit():
            ok, msg = False, "Servicio inválido."
        else:
            ok, msg = actualizar_servicio_nicho(
                nicho_actual["id"],
                int(srv_id_raw),
                nombre_srv,
                duracion_val,
                precio_val,
                activo=activo_val,
            )
    elif accion_srv == "eliminar":
        srv_id_raw = (request.form.get("servicio_id") or "").strip()
        if not srv_id_raw.isdigit():
            ok, msg = False, "Servicio inválido."
        else:
            ok, msg = eliminar_servicio_nicho(nicho_actual["id"], int(srv_id_raw))
    else:
        ok, msg = False, "Acción de servicio no válida."

    nicho_actual = obtener_nicho_por_id(nicho_actual["id"]) or nicho_actual
    datos = obtener_datos_panel(nicho_actual["id"])
    bi = obtener_analitica_bi(nicho_actual["id"])
    pqrs_lista = obtener_pqrs_panel(nicho_actual["id"])
    return _renderizar_crm_nicho(
        nicho_actual,
        datos,
        bi,
        pqrs_lista,
        modo_demo_selector=False,
        msg_clave_ok=msg if ok else None,
        msg_clave_err=None if ok else msg,
    )


@multi_bp.route("/negocio/pqrs", methods=["POST"])
def ruta_pqrs_negocio():
    inicializar_esquema_multi()
    nicho_actual = _obtener_nicho_autenticado_actual()
    if not nicho_actual:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    tenant_id_raw = (request.form.get("tenant_id") or "").strip()
    if tenant_id_raw and tenant_id_raw.isdigit() and int(tenant_id_raw) != int(nicho_actual["id"]):
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    pqrs_id_raw = (request.form.get("pqrs_id") or "").strip()
    accion_pqrs = (request.form.get("accion_pqrs") or "responder").strip()
    respuesta_txt = (request.form.get("respuesta_negocio") or "").strip()

    if not pqrs_id_raw.isdigit():
        ok, msg = False, "Radicado inválido."
    else:
        ok, msg = actualizar_pqrs_negocio(
            nicho_actual["id"],
            int(pqrs_id_raw),
            respuesta_txt,
            cerrar=(accion_pqrs == "cerrar"),
        )

    nicho_actual = obtener_nicho_por_id(nicho_actual["id"]) or nicho_actual
    datos = obtener_datos_panel(nicho_actual["id"])
    bi = obtener_analitica_bi(nicho_actual["id"])
    pqrs_lista = obtener_pqrs_panel(nicho_actual["id"])
    return _renderizar_crm_nicho(
        nicho_actual,
        datos,
        bi,
        pqrs_lista,
        modo_demo_selector=False,
        msg_clave_ok=msg if ok else None,
        msg_clave_err=None if ok else msg,
    )


@multi_bp.route("/negocio/personalizar", methods=["POST"])
def ruta_personalizar_negocio():
    inicializar_esquema_multi()
    nicho_actual = _obtener_nicho_autenticado_actual()
    if not nicho_actual:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    tenant_id_raw = (request.form.get("tenant_id") or "").strip()
    if tenant_id_raw and tenant_id_raw.isdigit() and int(tenant_id_raw) != int(nicho_actual["id"]):
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    nuevo_nombre = (request.form.get("nuevo_nombre") or "").strip()
    ok, msg = actualizar_nombre_nicho(nicho_actual["id"], nuevo_nombre)
    nicho_actual = obtener_nicho_por_id(nicho_actual["id"]) or nicho_actual

    datos = obtener_datos_panel(nicho_actual["id"])
    bi = obtener_analitica_bi(nicho_actual["id"])
    pqrs_lista = obtener_pqrs_panel(nicho_actual["id"])
    return _renderizar_crm_nicho(
        nicho_actual,
        datos,
        bi,
        pqrs_lista,
        modo_demo_selector=False,
        msg_clave_ok=msg if ok else None,
        msg_clave_err=None if ok else msg,
    )


@multi_bp.route("/negocio/recordatorios", methods=["POST"])
def ruta_recordatorios_negocio():
    inicializar_esquema_multi()
    nicho_actual = _obtener_nicho_autenticado_actual()
    if not nicho_actual:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    tenant_id_raw = (request.form.get("tenant_id") or "").strip()
    if tenant_id_raw and tenant_id_raw.isdigit() and int(tenant_id_raw) != int(nicho_actual["id"]):
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    nuevo_modo = (request.form.get("modo_recordatorio") or "24h").strip()
    ok, msg = actualizar_modo_recordatorio_nicho(nicho_actual["id"], nuevo_modo)
    nicho_actual = obtener_nicho_por_id(nicho_actual["id"]) or nicho_actual

    datos = obtener_datos_panel(nicho_actual["id"])
    bi = obtener_analitica_bi(nicho_actual["id"])
    pqrs_lista = obtener_pqrs_panel(nicho_actual["id"])
    return _renderizar_crm_nicho(
        nicho_actual,
        datos,
        bi,
        pqrs_lista,
        modo_demo_selector=False,
        msg_clave_ok=msg if ok else None,
        msg_clave_err=None if ok else msg,
    )


@multi_bp.route("/negocio/cambiar-clave", methods=["POST"])
def ruta_cambiar_clave_negocio():
    inicializar_esquema_multi()
    nicho_actual = _obtener_nicho_autenticado_actual()
    if not nicho_actual:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    tenant_id_raw = (request.form.get("tenant_id") or "").strip()
    if tenant_id_raw and tenant_id_raw.isdigit() and int(tenant_id_raw) != int(nicho_actual["id"]):
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    clave_actual = (request.form.get("clave_actual") or "").strip()
    clave_nueva = (request.form.get("clave_nueva") or "").strip()
    clave_confirmar = (request.form.get("clave_confirmar") or "").strip()

    msg_ok = None
    msg_err = None

    if not _verificar_y_migrar_password(nicho_actual["id"], clave_actual, nicho_actual["codigo_acceso"]):
        msg_err = "La contraseña actual no coincide."
    elif len(clave_nueva) < 4:
        msg_err = "La nueva contraseña debe tener al menos 4 caracteres."
    elif clave_nueva != clave_confirmar:
        msg_err = "La nueva contraseña y su confirmación no coinciden."
    else:
        if actualizar_contrasena_nicho(nicho_actual["id"], clave_nueva):
            nicho_actual = obtener_nicho_por_id(nicho_actual["id"]) or nicho_actual
            msg_ok = "Contraseña actualizada correctamente. Todos tus datos siguen intactos."
        else:
            msg_err = "No se pudo actualizar la contraseña."

    datos = obtener_datos_panel(nicho_actual["id"])
    bi = obtener_analitica_bi(nicho_actual["id"])
    pqrs_lista = obtener_pqrs_panel(nicho_actual["id"])
    resp = _renderizar_crm_nicho(
        nicho_actual,
        datos,
        bi,
        pqrs_lista,
        modo_demo_selector=False,
        msg_clave_ok=msg_ok,
        msg_clave_err=msg_err,
    )
    if msg_ok:
        _set_cookie_segura(resp, "nicho_sesion_id", str(nicho_actual["id"]))
        _set_cookie_segura(
            resp,
            f"nicho_auth_{nicho_actual['id']}",
            _firmar_token_nicho(nicho_actual["id"], nicho_actual["codigo_acceso"]),
        )
    return resp


@multi_bp.route("/negocio", methods=["GET", "POST"])
def ruta_acceso_por_nombre_y_clave():
    inicializar_esquema_multi()
    error_msg = None
    info_msg = "Sesión cerrada correctamente." if request.args.get("logout") == "1" else None
    modo_registro = request.args.get("registrar") == "1"

    if request.method == "POST":
        accion_form = request.form.get("accion_form", "login")
        usuario_negocio = (request.form.get("usuario_negocio") or "").strip()
        contrasena = (request.form.get("contrasena") or "").strip()

        bloqueado, seg_restantes = _esta_bloqueado_login("negocio", usuario_negocio)
        if bloqueado:
            error_msg = f"Demasiados intentos fallidos. Espera {seg_restantes} segundos para intentar de nuevo."
        elif accion_form == "registrar":
            modo_registro = True
            tipo_nicho = (request.form.get("tipo_nicho") or "general").strip()
            if not usuario_negocio or not contrasena:
                error_msg = "Completa el nombre del negocio y una contraseña."
            elif len(contrasena) < 4:
                error_msg = "La contraseña debe tener al menos 4 caracteres."
            elif existe_nicho_por_nombre(usuario_negocio):
                error_msg = "Ya existe un negocio registrado con ese nombre."
            else:
                creado = crear_nicho_independiente(usuario_negocio, tipo_nicho, contrasena, marcar_demo=False)
                nicho = obtener_nicho_por_id(creado["id"])
                _limpiar_intentos_login("negocio", usuario_negocio)
                datos = obtener_datos_panel(nicho["id"])
                bi = obtener_analitica_bi(nicho["id"])
                pqrs_lista = obtener_pqrs_panel(nicho["id"])
                resp = _renderizar_crm_nicho(nicho, datos, bi, pqrs_lista, modo_demo_selector=False)
                _set_cookie_segura(resp, "nicho_sesion_id", str(nicho["id"]))
                _set_cookie_segura(resp, f"nicho_auth_{nicho['id']}", _firmar_token_nicho(nicho["id"], nicho["codigo_acceso"]))
                return resp
        else:
            nicho = buscar_nicho_por_nombre_y_clave(usuario_negocio, contrasena)
            if nicho:
                _limpiar_intentos_login("negocio", usuario_negocio)
                datos = obtener_datos_panel(nicho["id"])
                bi = obtener_analitica_bi(nicho["id"])
                pqrs_lista = obtener_pqrs_panel(nicho["id"])
                resp = _renderizar_crm_nicho(nicho, datos, bi, pqrs_lista, modo_demo_selector=False)
                _set_cookie_segura(resp, "nicho_sesion_id", str(nicho["id"]))
                _set_cookie_segura(resp, f"nicho_auth_{nicho['id']}", _firmar_token_nicho(nicho["id"], nicho["codigo_acceso"]))
                return resp
            _registrar_intento_fallido("negocio", usuario_negocio)
            error_msg = "Usuario / Negocio o contraseña incorrectos."

    nicho_actual = _obtener_nicho_autenticado_actual() if not modo_registro else None
    if nicho_actual:
        datos = obtener_datos_panel(nicho_actual["id"])
        bi = obtener_analitica_bi(nicho_actual["id"])
        pqrs_lista = obtener_pqrs_panel(nicho_actual["id"])
        return _renderizar_crm_nicho(nicho_actual, datos, bi, pqrs_lista, modo_demo_selector=False)

    return _renderizar_tarjeta_acceso_negocio(error_msg=error_msg, modo_registro=modo_registro, info_msg=info_msg)


@multi_bp.route("/negocio/<slug>", methods=["GET", "POST"])
def ruta_negocio_independiente(slug: str):
    inicializar_esquema_multi()
    nicho = obtener_nicho_por_slug(slug)
    if not nicho:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    cookie_name = f"nicho_auth_{nicho['id']}"
    error_msg = None
    url_propia = url_for("multi_bp.ruta_negocio_independiente", slug=nicho["slug"])

    if request.method == "POST":
        bloqueado, seg_restantes = _esta_bloqueado_login("slug", nicho["slug"] or str(nicho["id"]))
        if bloqueado:
            error_msg = f"Demasiados intentos fallidos. Espera {seg_restantes} segundos."
        else:
            codigo_ingresado = (request.form.get("codigo_acceso") or request.form.get("contrasena") or "").strip()
            if _verificar_y_migrar_password(nicho["id"], codigo_ingresado, nicho["codigo_acceso"]):
                nicho = obtener_nicho_por_id(nicho["id"]) or nicho
                _limpiar_intentos_login("slug", nicho["slug"] or str(nicho["id"]))
                datos = obtener_datos_panel(nicho["id"])
                bi = obtener_analitica_bi(nicho["id"])
                pqrs_lista = obtener_pqrs_panel(nicho["id"])
                resp = _renderizar_crm_nicho(
                    nicho,
                    datos,
                    bi,
                    pqrs_lista,
                    modo_demo_selector=False,
                    url_panel_propio=url_propia,
                )
                _set_cookie_segura(resp, "nicho_sesion_id", str(nicho["id"]))
                _set_cookie_segura(resp, cookie_name, _firmar_token_nicho(nicho["id"], nicho["codigo_acceso"]))
                return resp
            _registrar_intento_fallido("slug", nicho["slug"] or str(nicho["id"]))
            error_msg = "Contraseña incorrecta para este negocio."

    token_actual = request.cookies.get(cookie_name, "")
    if _verificar_token_nicho(token_actual, nicho["id"], nicho["codigo_acceso"]):
        datos = obtener_datos_panel(nicho["id"])
        bi = obtener_analitica_bi(nicho["id"])
        pqrs_lista = obtener_pqrs_panel(nicho["id"])
        return _renderizar_crm_nicho(
            nicho,
            datos,
            bi,
            pqrs_lista,
            modo_demo_selector=False,
            url_panel_propio=url_propia,
        )

    login_html = """
    <!doctype html>
    <html lang="es">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Acceso · {{ nicho.nombre }}</title>
      <script src="https://cdn.tailwindcss.com"></script>
    </head>
    <body class="bg-slate-200/70 min-h-screen flex items-center justify-center p-4">
      <div class="bg-white rounded-2xl p-6 w-full max-w-sm shadow-md border border-slate-200 space-y-4">
        <h1 class="text-xl font-bold text-slate-900">🔒 Acceso · {{ nicho.nombre }}</h1>
        {% if error_msg %}
          <div class="bg-rose-50 border border-rose-200 text-rose-700 text-xs rounded-lg px-3 py-2">{{ error_msg }}</div>
        {% endif %}
        <form method="POST" class="space-y-3">
          <div>
            <label class="block text-sm font-medium text-slate-800 mb-1">Contraseña:</label>
            <input type="password" name="codigo_acceso" required autofocus
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-900 focus:outline-none focus:border-blue-600">
          </div>
          <button type="submit" class="bg-blue-600 hover:bg-blue-700 text-white font-medium text-sm px-4 py-2.5 rounded-lg transition">
            Entrar al Panel
          </button>
        </form>
        <div class="pt-1">
          <a href="/negocio" class="text-sm text-blue-600 hover:underline font-medium">Entrar con usuario y contraseña</a>
        </div>
      </div>
    </body>
    </html>
    """
    return _sin_cache(make_response(render_template_string(login_html, nicho=nicho, error_msg=error_msg)))


@multi_bp.route("/admin/logout", methods=["GET", "POST"])
def ruta_logout_admin():
    resp = _sin_cache(redirect("/admin"))
    _borrar_cookie_segura(resp, "admin_session")
    return resp


@multi_bp.route("/admin", methods=["GET", "POST"])
def ruta_admin_ventas():
    inicializar_esquema_multi()
    error_login = None
    msg_admin_ok = None
    msg_admin_err = None

    if request.method == "POST" and request.form.get("accion_auth") == "login":
        bloqueado, seg_restantes = _esta_bloqueado_login("admin", "global")
        if bloqueado:
            error_login = f"Demasiados intentos fallidos. Espera {seg_restantes} segundos."
        else:
            clave = (request.form.get("clave_admin") or "").strip()
            if hmac.compare_digest(clave, _admin_key_esperada()):
                _limpiar_intentos_login("admin", "global")
                resp = redirect("/admin")
                _set_cookie_segura(resp, "admin_session", _firmar_token_admin())
                return resp
            _registrar_intento_fallido("admin", "global")
            error_login = "Clave de administración incorrecta."

    if not _esta_autenticado_admin():
        admin_login_html = """
        <!doctype html>
        <html lang="es">
        <head>
          <meta charset="utf-8">
          <meta name="viewport" content="width=device-width, initial-scale=1">
          <title>Consola de Ventas y Nichos</title>
          <script src="https://cdn.tailwindcss.com"></script>
        </head>
        <body class="bg-slate-950 text-white min-h-screen flex items-center justify-center p-4">
          <div class="bg-slate-900 border border-slate-800 rounded-2xl p-6 w-full max-w-sm shadow-xl space-y-4">
            <div>
              <span class="text-xs uppercase tracking-wider text-indigo-400 font-semibold">Administración y Ventas</span>
              <h1 class="text-xl font-bold mt-1">Gestión de Nichos</h1>
              <p class="text-xs text-slate-400 mt-1">Crea cuentas independientes para cada cliente, su línea WhatsApp y recordatorios.</p>
            </div>
            {% if error_login %}
              <div class="bg-rose-500/15 border border-rose-500/40 text-rose-200 text-xs rounded-xl px-3 py-2">{{ error_login }}</div>
            {% endif %}
            <form method="POST" class="space-y-3">
              <input type="hidden" name="accion_auth" value="login">
              <div>
                <label class="block text-xs text-slate-300 mb-1">Clave de administrador</label>
                <input type="password" name="clave_admin" required autofocus
                  class="w-full bg-slate-800 border border-slate-700 rounded-xl px-3 py-2 text-sm text-white focus:outline-none focus:border-indigo-400">
              </div>
              <button type="submit" class="w-full bg-indigo-500 hover:bg-indigo-400 text-white font-semibold text-sm py-2.5 rounded-xl transition">
                Ingresar a consola
              </button>
            </form>
          </div>
        </body>
        </html>
        """
        return _sin_cache(make_response(render_template_string(admin_login_html, error_login=error_login)))

    if request.method == "POST":
        accion = request.form.get("accion", "")
        if accion == "crear_nicho":
            nombre_nuevo = (request.form.get("nombre") or "").strip()
            tipo_nuevo = (request.form.get("tipo_nicho") or "general").strip()
            codigo_nuevo = (request.form.get("codigo_acceso") or "").strip()
            numero_wa_nuevo = (request.form.get("numero_whatsapp") or "").strip()
            dias_desc_nuevo = (request.form.get("dias_descanso") or "").strip()
            modo_rec_nuevo = (request.form.get("modo_recordatorio") or "24h").strip()
            marcar_demo = request.form.get("marcar_demo") == "1"
            if not nombre_nuevo:
                msg_admin_err = "Debes escribir el nombre del negocio."
            elif codigo_nuevo and len(codigo_nuevo) < 4:
                msg_admin_err = "Si defines una contraseña, debe tener al menos 4 caracteres."
            elif existe_nicho_por_nombre(nombre_nuevo):
                msg_admin_err = "Ya existe un negocio con ese nombre."
            else:
                try:
                    creado = crear_nicho_independiente(
                        nombre_nuevo,
                        tipo_nuevo,
                        codigo_nuevo,
                        marcar_demo=marcar_demo,
                        numero_whatsapp=numero_wa_nuevo,
                        dias_descanso=dias_desc_nuevo,
                        modo_recordatorio=modo_rec_nuevo,
                    )
                    if creado.get("clave_generada"):
                        msg_admin_ok = (
                            f"Negocio '{creado['nombre']}' (#{creado['id']}) creado. "
                            f"Contraseña inicial generada (cópiala ahora): {creado['clave_generada']}"
                        )
                    else:
                        msg_admin_ok = f"Negocio '{creado['nombre']}' (#{creado['id']}) creado correctamente."
                except psycopg2.IntegrityError:
                    msg_admin_err = "Ese número de WhatsApp ya está asignado a otro negocio."
        elif accion == "activar_demo":
            tid_demo = request.form.get("tenant_id")
            if tid_demo:
                cambiar_tenant_demo(int(tid_demo))
            return redirect("/admin")
        elif accion == "eliminar_nicho":
            tid_del = request.form.get("tenant_id")
            if tid_del and tid_del.isdigit():
                eliminar_nicho_admin(int(tid_del))
            return redirect("/admin")
        elif accion == "cambiar_clave_nicho":
            tid_clave = (request.form.get("tenant_id") or "").strip()
            nueva_clave = (request.form.get("nueva_clave") or "").strip()
            if tid_clave.isdigit():
                nicho_obj = obtener_nicho_por_id(int(tid_clave))
                if not nicho_obj:
                    msg_admin_err = "El negocio no existe."
                elif len(nueva_clave) < 4:
                    msg_admin_err = "La nueva contraseña debe tener al menos 4 caracteres."
                elif actualizar_contrasena_nicho(int(tid_clave), nueva_clave):
                    msg_admin_ok = f"Contraseña actualizada para '{nicho_obj['nombre']}' (#{nicho_obj['id']})."
                else:
                    msg_admin_err = "No se pudo actualizar la contraseña."
        elif accion == "actualizar_whatsapp_nicho":
            tid_wa = (request.form.get("tenant_id") or "").strip()
            nuevo_wa = (request.form.get("numero_whatsapp") or "").strip()
            if tid_wa.isdigit():
                ok_wa, texto_wa = actualizar_numero_whatsapp_nicho(int(tid_wa), nuevo_wa)
                if ok_wa:
                    msg_admin_ok = texto_wa
                else:
                    msg_admin_err = texto_wa
        elif accion == "actualizar_descanso_nicho":
            tid_desc = (request.form.get("tenant_id") or "").strip()
            nuevo_desc = (request.form.get("dias_descanso") or "").strip()
            if tid_desc.isdigit():
                ok_d, texto_d = actualizar_dias_descanso_nicho(int(tid_desc), nuevo_desc)
                if ok_d:
                    msg_admin_ok = texto_d
                else:
                    msg_admin_err = texto_d
        elif accion == "actualizar_recordatorio_nicho":
            tid_rec = (request.form.get("tenant_id") or "").strip()
            nuevo_rec = (request.form.get("modo_recordatorio") or "24h").strip()
            if tid_rec.isdigit():
                ok_r, texto_r = actualizar_modo_recordatorio_nicho(int(tid_rec), nuevo_rec)
                if ok_r:
                    msg_admin_ok = texto_r
                else:
                    msg_admin_err = texto_r

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            mes_actual = _periodo_actual_str()
            cur.execute("SELECT id, nombre, tipo_nicho, demo_activo, slug, codigo_acceso, numero_whatsapp, COALESCE(modo_recordatorio, '24h') FROM tenants ORDER BY id ASC;")
            nichos = []
            for r in cur.fetchall():
                uso_n = _resumen_uso_mensual(cur, r[0], mes_actual)
                dias_n = _obtener_dias_descanso_nicho(cur, r[0])
                modo_r = r[7] or "24h"
                nichos.append({
                    "id": r[0],
                    "nombre": r[1],
                    "tipo_nicho": r[2],
                    "demo_activo": bool(r[3]),
                    "slug": r[4],
                    "tiene_clave": bool(r[5]),
                    "numero_whatsapp": r[6] or "",
                    "modo_recordatorio": modo_r,
                    "modo_recordatorio_txt": MODOS_RECORDATORIO_VALIDOS.get(modo_r, "1 día antes (24 h)"),
                    "dias_descanso_txt": _formatear_dias_descanso(dias_n),
                    "dias_descanso_raw": ",".join(str(d) for d in sorted(dias_n)),
                    "uso_sms": uso_n,
                })
    finally:
        conn.close()

    admin_html = """
    <!doctype html>
    <html lang="es">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Consola de Nichos y Ventas</title>
      <script src="https://cdn.tailwindcss.com"></script>
    </head>
    <body class="bg-slate-100 text-slate-800 antialiased">
      <header class="bg-slate-950 text-white border-b border-slate-800">
        <div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div>
            <span class="text-xs uppercase tracking-wider text-indigo-400 font-semibold">Consola Comercial</span>
            <h1 class="text-xl font-bold">Nichos Independientes, Líneas y Recordatorios</h1>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <a href="/cron/recordatorios?key={{ admin_key }}" class="text-xs bg-sky-500/20 text-sky-300 border border-sky-400/30 hover:bg-sky-500/30 px-3 py-1.5 rounded-xl transition">▶ Probar envío recordatorios</a>
            <a href="/negocio" class="text-xs bg-emerald-500/20 text-emerald-300 border border-emerald-400/30 hover:bg-emerald-500/30 px-3 py-1.5 rounded-xl transition">Ingreso /negocio</a>
            <a href="/panel-demo" class="text-xs bg-white/10 hover:bg-white/20 px-3 py-1.5 rounded-xl transition">Ver /panel-demo</a>
            <a href="/admin/logout" class="text-xs bg-rose-600 hover:bg-rose-700 text-white px-3 py-1.5 rounded-xl font-semibold transition">Cerrar sesión</a>
          </div>
        </div>
      </header>

      <main class="max-w-5xl mx-auto px-4 py-6 space-y-6">
        {% if msg_admin_ok %}
          <div class="bg-emerald-50 border border-emerald-200 text-emerald-800 text-sm rounded-2xl px-4 py-3 font-medium">
            ✅ {{ msg_admin_ok }}
          </div>
        {% endif %}
        {% if msg_admin_err %}
          <div class="bg-rose-50 border border-rose-200 text-rose-800 text-sm rounded-2xl px-4 py-3 font-medium">
            ⚠️ {{ msg_admin_err }}
          </div>
        {% endif %}

        <section class="bg-white rounded-2xl p-5 shadow-sm border border-slate-200">
          <h2 class="font-bold text-slate-800 mb-3">➕ Crear nuevo nicho independiente para cliente</h2>
          <form method="POST" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-7 gap-3 items-end">
            <input type="hidden" name="accion" value="crear_nicho">
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Usuario / Negocio</label>
              <input type="text" name="nombre" required placeholder="Ej. Colegio San José"
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm">
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Tipo de nicho</label>
              <select name="tipo_nicho" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">
                <option value="educacion">Colegio / Universidad / Educación</option>
                <option value="odontologia">Clínica Odontológica / Salud</option>
                <option value="salon">Salón / Peinados</option>
                <option value="canino">Estética Canina</option>
                <option value="conjunto">Conjunto / Administración</option>
                <option value="general">General</option>
              </select>
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Número WhatsApp</label>
              <input type="text" name="numero_whatsapp" placeholder="Ej. +573001234567"
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm font-mono">
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Días sin servicio</label>
              <input type="text" name="dias_descanso" placeholder="Ej. martes o domingo"
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm">
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Recordatorio</label>
              <select name="modo_recordatorio" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">
                {% for k_rec, v_rec in modos_rec.items() %}
                  <option value="{{ k_rec }}" {% if k_rec == '24h' %}selected{% endif %}>{{ v_rec }}</option>
                {% endfor %}
              </select>
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">Contraseña</label>
              <input type="password" name="codigo_acceso" placeholder="Auto si vacío"
                class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm">
            </div>
            <div class="flex items-center gap-3">
              <label class="flex items-center gap-1.5 text-xs text-slate-700">
                <input type="checkbox" name="marcar_demo" value="1" class="rounded">
                Demo
              </label>
              <button type="submit" class="bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-semibold px-4 py-2 rounded-xl transition">
                Crear
              </button>
            </div>
          </form>
        </section>

        <section class="bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden">
          <div class="px-5 py-4 border-b border-slate-100 flex items-center justify-between">
            <h2 class="font-bold text-slate-800">🏢 Nichos registrados ({{ nichos|length }})</h2>
            <span class="text-xs text-slate-500">URL Cron: <code class="bg-slate-100 px-1.5 py-0.5 rounded">/cron/recordatorios?key=...</code></span>
          </div>
          <div class="divide-y divide-slate-100">
            {% for n in nichos %}
            <div class="p-4 flex flex-col gap-3">
              <div class="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
                <div class="space-y-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="font-bold text-slate-900">{{ n.nombre }}</span>
                    <span class="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">#{{ n.id }} · {{ n.tipo_nicho }}</span>
                    <span class="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 font-semibold">
                      Sin servicio: {{ n.dias_descanso_txt }}
                    </span>
                    <span class="text-xs px-2 py-0.5 rounded-full bg-sky-100 text-sky-800 font-semibold">
                      ⏰ {{ n.modo_recordatorio_txt }}
                    </span>
                    {% if n.numero_whatsapp %}
                      <span class="text-xs px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 font-mono font-semibold">{{ n.numero_whatsapp }}</span>
                    {% else %}
                      <span class="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 font-medium">Sin línea propia (usa Sandbox)</span>
                    {% endif %}
                    {% if n.demo_activo %}
                      <span class="text-xs px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-700 font-semibold">Demo activa</span>
                    {% endif %}
                  </div>
                  <p class="text-xs text-slate-600">
                    Usuario / Negocio: <span class="font-semibold text-slate-800">{{ n.nombre }}</span>
                    · Clave: <span class="font-mono bg-slate-100 px-2 py-0.5 rounded text-slate-800">{{ "Protegida (hash)" if n.tiene_clave else "Sin clave" }}</span>
                    · Mes {{ n.uso_sms.periodo_mes }} ({{ n.uso_sms.total }}/2.000 msg)
                  </p>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                  <a href="/negocio" class="text-xs bg-indigo-600 hover:bg-indigo-700 text-white px-3 py-1.5 rounded-lg font-medium transition">
                    Probar ingreso
                  </a>
                  <form method="POST">
                    <input type="hidden" name="accion" value="activar_demo">
                    <input type="hidden" name="tenant_id" value="{{ n.id }}">
                    <button type="submit" class="text-xs bg-slate-200 hover:bg-slate-300 text-slate-800 px-3 py-1.5 rounded-lg font-medium transition">
                      Usar como demo
                    </button>
                  </form>
                  <form method="POST">
                    <input type="hidden" name="accion" value="eliminar_nicho">
                    <input type="hidden" name="tenant_id" value="{{ n.id }}">
                    <button type="submit" class="text-xs bg-rose-100 hover:bg-rose-600 hover:text-white text-rose-700 px-3 py-1.5 rounded-lg font-medium transition">
                      Eliminar
                    </button>
                  </form>
                </div>
              </div>

              <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-2">
                <form method="POST" class="flex flex-col sm:flex-row sm:items-center gap-2 bg-slate-50 border border-slate-200/80 rounded-xl p-2.5">
                  <input type="hidden" name="accion" value="actualizar_whatsapp_nicho">
                  <input type="hidden" name="tenant_id" value="{{ n.id }}">
                  <label class="text-xs font-semibold text-slate-600 shrink-0">📱 WA:</label>
                  <input type="text" name="numero_whatsapp" value="{{ n.numero_whatsapp }}" placeholder="Ej. +573001234567"
                    class="flex-1 min-w-0 bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-xs font-mono text-slate-900">
                  <button type="submit" class="text-xs bg-emerald-600 hover:bg-emerald-700 text-white px-2.5 py-1.5 rounded-lg font-semibold transition shrink-0">
                    Guardar
                  </button>
                </form>

                <form method="POST" class="flex flex-col sm:flex-row sm:items-center gap-2 bg-slate-50 border border-slate-200/80 rounded-xl p-2.5">
                  <input type="hidden" name="accion" value="actualizar_descanso_nicho">
                  <input type="hidden" name="tenant_id" value="{{ n.id }}">
                  <label class="text-xs font-semibold text-slate-600 shrink-0">🚫 Descanso:</label>
                  <input type="text" name="dias_descanso" value="{{ n.dias_descanso_raw }}" placeholder="Ej. martes"
                    class="flex-1 min-w-0 bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-xs text-slate-900">
                  <button type="submit" class="text-xs bg-amber-600 hover:bg-amber-700 text-white px-2.5 py-1.5 rounded-lg font-semibold transition shrink-0">
                    Guardar
                  </button>
                </form>

                <form method="POST" class="flex flex-col sm:flex-row sm:items-center gap-2 bg-slate-50 border border-slate-200/80 rounded-xl p-2.5">
                  <input type="hidden" name="accion" value="actualizar_recordatorio_nicho">
                  <input type="hidden" name="tenant_id" value="{{ n.id }}">
                  <label class="text-xs font-semibold text-slate-600 shrink-0">⏰ Rec.:</label>
                  <select name="modo_recordatorio" class="flex-1 min-w-0 bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-xs text-slate-900">
                    {% for k_rec, v_rec in modos_rec.items() %}
                      <option value="{{ k_rec }}" {% if n.modo_recordatorio == k_rec %}selected{% endif %}>{{ v_rec }}</option>
                    {% endfor %}
                  </select>
                  <button type="submit" class="text-xs bg-sky-600 hover:bg-sky-700 text-white px-2.5 py-1.5 rounded-lg font-semibold transition shrink-0">
                    Guardar
                  </button>
                </form>

                <form method="POST" class="flex flex-col sm:flex-row sm:items-center gap-2 bg-slate-50 border border-slate-200/80 rounded-xl p-2.5">
                  <input type="hidden" name="accion" value="cambiar_clave_nicho">
                  <input type="hidden" name="tenant_id" value="{{ n.id }}">
                  <label class="text-xs font-semibold text-slate-600 shrink-0">🔑 Clave:</label>
                  <input type="password" name="nueva_clave" minlength="4" required placeholder="Nueva clave"
                    class="flex-1 min-w-0 bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-xs text-slate-900">
                  <button type="submit" class="text-xs bg-slate-900 hover:bg-indigo-600 text-white px-2.5 py-1.5 rounded-lg font-semibold transition shrink-0">
                    Cambiar
                  </button>
                </form>
              </div>
            </div>
            {% endfor %}
          </div>
        </section>
      </main>
    </body>
    </html>
    """
    return _sin_cache(
        make_response(
            render_template_string(
                admin_html,
                nichos=nichos,
                msg_admin_ok=msg_admin_ok,
                msg_admin_err=msg_admin_err,
                modos_rec=MODOS_RECORDATORIO_VALIDOS,
                admin_key=_admin_key_esperada(),
            )
        )
    )


@multi_bp.route("/admin/cambiar-demo", methods=["POST"])
def ruta_cambiar_demo():
    if not _esta_autenticado_admin():
        return redirect("/admin")
    tenant_id_elegido = (request.form.get("tenant_id") or "").strip()
    if tenant_id_elegido.isdigit():
        cambiar_tenant_demo(int(tenant_id_elegido))
    return redirect("/panel-demo")


@multi_bp.route("/admin/cita-accion", methods=["POST"])
def ruta_cita_accion():
    tenant_id_raw = (request.form.get("tenant_id") or "").strip()
    cita_id_raw = (request.form.get("cita_id") or "").strip()
    accion = (request.form.get("accion") or "").strip()
    origen = (request.form.get("origen") or "").strip()
    return_url = (request.form.get("return_url") or "").strip()

    if not tenant_id_raw.isdigit() or not cita_id_raw.isdigit():
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    tenant_id = int(tenant_id_raw)
    cita_id = int(cita_id_raw)

    es_admin = _esta_autenticado_admin()
    nicho_actual = _obtener_nicho_autenticado_actual()
    es_dueno_nicho = bool(nicho_actual and int(nicho_actual["id"]) == tenant_id)

    if not es_admin and not es_dueno_nicho:
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))

    if accion in ("pagar", "cancelar", "limpiar_alertas"):
        actualizar_estado_cita_crm(tenant_id, cita_id, accion)

    if origen == "negocio" or (es_dueno_nicho and not es_admin):
        if return_url.startswith("/negocio"):
            return redirect(return_url)
        return redirect(url_for("multi_bp.ruta_acceso_por_nombre_y_clave"))
    return redirect(url_for("multi_bp.ruta_panel_demo"))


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
    return _renderizar_crm_nicho(tenant, datos, bi, pqrs_lista, modo_demo_selector=True)


@multi_bp.route("/cron/recordatorios", methods=["GET", "POST"])
def ruta_cron_recordatorios():
    clave_req = (request.args.get("key") or request.headers.get("X-Cron-Key") or "").strip()
    autorizado = _esta_autenticado_admin() or (
        bool(clave_req) and hmac.compare_digest(clave_req, _admin_key_esperada())
    )
    if not autorizado:
        return jsonify({"ok": False, "error": "No autorizado"}), 403
    resultado = ejecutar_recordatorios_citas()
    return jsonify(resultado), 200


@multi_bp.route("/whatsapp/demo", methods=["POST"])
@multi_bp.route("/whatsapp/webhook", methods=["POST"])
def ruta_whatsapp_webhook():
    if not _validar_firma_twilio():
        return "Firma de webhook no válida", 403
    telefono_cliente = request.form.get("From", "")
    numero_negocio = request.form.get("To", "")
    cuerpo = request.form.get("Body", "")
    respuesta = procesar_mensaje_whatsapp(
        telefono_cliente,
        cuerpo,
        numero_destino_to=numero_negocio,
    )
    resp = MessagingResponse()
    resp.message(respuesta)
    return str(resp), 200
