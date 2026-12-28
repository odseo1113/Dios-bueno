import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from flask import Blueprint, Response, jsonify, request, session
import psycopg2

from extension_nichos_y_cuotas import (
    configurar_descanso_semanal_profesional,
    obtener_resumen_equipo_crm,
    registrar_atencion_sin_cita,
    registrar_descanso_puntual_profesional,
    verificar_y_renovar_sesion_tenant,
)

equipo_bp = Blueprint("equipo_bp", __name__)


def _conn():
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL no configurada")
    return psycopg2.connect(url)


def _fecha_bogota_hoy() -> date:
    try:
        return datetime.now(ZoneInfo("America/Bogota")).date()
    except Exception:
        return (datetime.utcnow() + timedelta(hours=-5)).date()


def _leer_payload() -> dict:
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        return request.form.to_dict()
    return {}


def _autorizado(tenant_id: int) -> bool:
    # 1) Sesión activa de administrador
    if session.get("admin") or session.get("es_admin") or session.get("admin_ok"):
        return True

    # 2) Sesión activa del dueño del negocio/tenant (soporta distintas claves de login)
    sesion_activa = any(
        bool(session.get(k))
        for k in (
            "usuario",
            "logged_in",
            "negocio_logueado",
            "negocio_id",
            "tenant_id",
            "business_id",
        )
    )
    if sesion_activa:
        for clave in ("business_id", "tenant_id", "negocio_id"):
            val = session.get(clave)
            if val is not None:
                try:
                    if int(val) == int(tenant_id):
                        return True
                except (TypeError, ValueError):
                    if str(val).strip() == str(tenant_id):
                        return True

    # 3) Token por cabecera, query o JSON + validación de extensión
    body = _leer_payload()
    token = (
        request.headers.get("X-Tenant-Token")
        or request.args.get("token")
        or body.get("token")
        or ""
    ).strip()
    es_admin = str(request.headers.get("X-Admin", "")).lower() in ("1", "true", "yes")
    if not token and not es_admin:
        return False
    try:
        return bool(
            verificar_y_renovar_sesion_tenant(int(tenant_id), token, es_admin=es_admin)
        )
    except Exception:
        return False


@equipo_bp.route("/negocio/<int:tenant_id>/equipo/panel", methods=["GET"])
def panel_equipo_crm(tenant_id: int):
    if not _autorizado(tenant_id):
        return Response(
            "No autorizado para ver este panel de equipo.",
            status=401,
            mimetype="text/plain; charset=utf-8",
        )

    token_q = (request.args.get("token") or "").replace('"', "").replace("'", "")
    html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Equipo CRM — Negocio #{tenant_id}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; margin: 16px; background: #f6f7f9; color: #16181d; }}
    .wrap {{ max-width: 820px; margin: 0 auto; }}
    .card {{ background: #fff; border: 1px solid #dfe3ea; border-radius: 10px; padding: 14px; margin-bottom: 14px; }}
    h2, h3 {{ margin: 0 0 10px; }}
    .grid {{ display: grid; gap: 8px; }}
    .row {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    input, select, button {{ padding: 9px 10px; border-radius: 7px; border: 1px solid #c9d1dc; font-size: 14px; }}
    button {{ background: #111827; color: #fff; border: none; cursor: pointer; }}
    button.sec {{ background: #374151; }}
    button.warn {{ background: #991b1b; }}
    .prof {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px; margin-bottom: 8px; background: #fafafa; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #e5e7eb; }}
    .badge.ok {{ background: #dcfce7; color: #166534; }}
    .badge.off {{ background: #fee2e2; color: #991b1b; }}
    .msg {{ margin-top: 8px; font-size: 13px; color: #065f46; min-height: 18px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h2>Gestión de Equipo — Negocio #{tenant_id}</h2>
      <div class="row">
        <input type="date" id="fecha-consulta" />
        <button type="button" class="sec" onclick="cargarEquipo()">Actualizar</button>
      </div>
      <div id="msg-global" class="msg"></div>
    </div>

    <div class="card">
      <h3>Agregar profesional</h3>
      <form id="form-prof" class="grid">
        <input id="prof-nombre" placeholder="Nombre (ej. Ana Gómez)" required />
        <input id="prof-descanso" placeholder="Días descanso semana (0=Lun..6=Dom, ej. 6)" />
        <div class="row">
          <input id="prof-ini" value="08:00" style="width:95px;" />
          <input id="prof-fin" value="19:00" style="width:95px;" />
          <select id="prof-modo">
            <option value="balanceo_automatico">Balanceo automático (menor carga)</option>
            <option value="seleccion_cliente">Selección del cliente</option>
          </select>
        </div>
        <button type="submit">Guardar profesional</button>
      </form>
    </div>

    <div class="card">
      <h3>Registrar atención sin cita (walk-in)</h3>
      <form id="form-walkin" class="row">
        <select id="walkin-prof"></select>
        <input id="walkin-servicio" placeholder="Servicio (ej. Corte)" value="Servicio rápido" required />
        <input id="walkin-min" type="number" value="30" min="5" style="width:90px;" />
        <input id="walkin-monto" type="number" value="0" min="0" step="100" style="width:110px;" />
        <button type="submit">Registrar walk-in</button>
      </form>
    </div>

    <div class="card">
      <h3>Equipo del día</h3>
      <div id="lista-equipo">Cargando...</div>
    </div>
  </div>

  <script>
    const TENANT_ID = {int(tenant_id)};
    const TOKEN = "{token_q}";
    const headers = {{ "Content-Type": "application/json" }};
    if (TOKEN) headers["X-Tenant-Token"] = TOKEN;

    const fechaInput = document.getElementById("fecha-consulta");
    const hoyLocal = new Intl.DateTimeFormat("en-CA", {{
      timeZone: "America/Bogota",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }}).format(new Date());
    fechaInput.value = hoyLocal;

    function setMsg(text, err = false) {{
      const el = document.getElementById("msg-global");
      el.style.color = err ? "#991b1b" : "#065f46";
      el.textContent = text || "";
    }}

    function urlConToken(base) {{
      const f = encodeURIComponent(fechaInput.value || hoyLocal);
      const t = TOKEN ? `&token=${{encodeURIComponent(TOKEN)}}` : "";
      return `${{base}}?fecha=${{f}}${{t}}`;
    }}

    async function apiFetch(url, opts = {{}}) {{
      const resp = await fetch(url, {{
        credentials: "same-origin",
        headers,
        ...opts,
      }});
      const text = await resp.text();
      let data = {{}};
      try {{ data = text ? JSON.parse(text) : {{}}; }} catch (_) {{ data = {{ ok: false, error: text || `HTTP ${{resp.status}}` }}; }}
      if (!resp.ok && data.ok === undefined) data.ok = false;
      return data;
    }}

    async function cargarEquipo() {{
      const data = await apiFetch(urlConToken(`/negocio/${{TENANT_ID}}/equipo`));
      const box = document.getElementById("lista-equipo");
      const sel = document.getElementById("walkin-prof");
      if (!data.ok) {{
        box.textContent = "Error al cargar equipo: " + (data.error || "desconocido");
        return;
      }}
      const equipo = data.equipo || [];
      sel.innerHTML = equipo
        .filter(p => p.activo && !p.en_descanso_hoy)
        .map(p => `<option value="${{p.id}}">${{p.nombre}}</option>`)
        .join("") || `<option value="">Sin disponibles</option>`;

      if (!equipo.length) {{
        box.textContent = "Aún no hay profesionales registrados.";
        return;
      }}

      box.innerHTML = equipo.map(p => `
        <div class="prof">
          <div class="row" style="justify-content:space-between;align-items:center;">
            <div>
              <strong>${{p.nombre}}</strong>
              <span class="badge ${{p.activo ? "ok" : "off"}}">${{p.activo ? "Activo" : "Inactivo"}}</span>
              ${{p.en_descanso_hoy ? `<span class="badge off">Descansa hoy</span>` : ""}}
            </div>
            <div style="font-size:13px;color:#4b5563;">Jornada: ${{p.jornada || "08:00-19:00"}}</div>
          </div>
          <div style="margin-top:6px;font-size:13px;">
            Citas hoy: <strong>${{p.total_citas ?? 0}}</strong> · Walk-in: <strong>${{p.total_walk_in ?? 0}}</strong> · Descanso semanal: <code>${{p.dias_descanso_semana || "-"}}</code>
          </div>
          <div class="row" style="margin-top:8px;">
            <button type="button" class="sec" onclick="toggleActivo(${{p.id}}, ${{!p.activo}})">${{p.activo ? "Desactivar" : "Activar"}}</button>
            <button type="button" class="warn" onclick="descansoHoy(${{p.id}})">Descanso en fecha</button>
          </div>
        </div>
      `).join("");
    }}

    async function toggleActivo(profId, activo) {{
      const out = await apiFetch(`/negocio/${{TENANT_ID}}/equipo/${{profId}}/estado`, {{
        method: "POST", body: JSON.stringify({{ activo }})
      }});
      if (out.ok) {{ setMsg("Estado actualizado."); cargarEquipo(); }}
      else setMsg(out.error || "No se pudo actualizar.", true);
    }}

    async function descansoHoy(profId) {{
      const fecha = fechaInput.value || hoyLocal;
      const motivo = prompt("Motivo del descanso (ej. permiso, incapacidad):", "permiso") || "descanso";
      const out = await apiFetch(`/negocio/${{TENANT_ID}}/equipo/${{profId}}/descanso-puntual`, {{
        method: "POST", body: JSON.stringify({{ fecha, motivo }})
      }});
      if (out.ok) {{ setMsg("Descanso registrado para " + fecha); cargarEquipo(); }}
      else setMsg(out.error || "No se pudo registrar descanso.", true);
    }}

    document.getElementById("form-prof").addEventListener("submit", async (e) => {{
      e.preventDefault();
      const payload = {{
        nombre: document.getElementById("prof-nombre").value,
        dias_descanso_semana: document.getElementById("prof-descanso").value,
        horario_inicio_jornada: document.getElementById("prof-ini").value,
        horario_fin_jornada: document.getElementById("prof-fin").value,
        modo_asignacion: document.getElementById("prof-modo").value,
      }};
      const out = await apiFetch(`/negocio/${{TENANT_ID}}/equipo`, {{
        method: "POST", body: JSON.stringify(payload)
      }});
      if (out.ok) {{ e.target.reset(); setMsg("Profesional agregado."); cargarEquipo(); }}
      else setMsg(out.error || "Error al guardar.", true);
    }});

    document.getElementById("form-walkin").addEventListener("submit", async (e) => {{
      e.preventDefault();
      const profId = document.getElementById("walkin-prof").value;
      if (!profId) return setMsg("Selecciona un profesional disponible.", true);
      const payload = {{
        profesional_id: Number(profId),
        servicio_nombre: document.getElementById("walkin-servicio").value,
        duracion_min: Number(document.getElementById("walkin-min").value || 30),
        monto: Number(document.getElementById("walkin-monto").value || 0),
        fecha: fechaInput.value || hoyLocal,
      }};
      const out = await apiFetch(`/negocio/${{TENANT_ID}}/equipo/walk-in`, {{
        method: "POST", body: JSON.stringify(payload)
      }});
      if (out.ok) {{ setMsg("Walk-in registrado."); cargarEquipo(); }}
      else setMsg(out.error || "Error al registrar walk-in.", true);
    }});

    cargarEquipo();
  </script>
</body>
</html>"""
    return Response(html, mimetype="text/html; charset=utf-8")


@equipo_bp.route("/negocio/<int:tenant_id>/equipo", methods=["GET"])
def api_resumen_equipo(tenant_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    fecha_str = (request.args.get("fecha") or "").strip()
    try:
        fecha_obj = date.fromisoformat(fecha_str) if fecha_str else _fecha_bogota_hoy()
    except ValueError:
        return jsonify({"ok": False, "error": "fecha_invalida"}), 400
    res = obtener_resumen_equipo_crm(tenant_id, fecha_obj)
    return jsonify(res if isinstance(res, dict) else {"ok": True, "equipo": res})


@equipo_bp.route("/negocio/<int:tenant_id>/equipo", methods=["POST"])
def api_crear_profesional(tenant_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    data = _leer_payload()
    nombre = (data.get("nombre") or "").strip()
    if not nombre:
        return jsonify({"ok": False, "error": "nombre_requerido"}), 400

    dias_descanso = str(data.get("dias_descanso_semana") or "").strip()
    h_ini = (str(data.get("horario_inicio_jornada") or "08:00")).strip()[:5]
    h_fin = (str(data.get("horario_fin_jornada") or "19:00")).strip()[:5]
    modo = (str(data.get("modo_asignacion") or "balanceo_automatico")).strip()

    conn = _conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO profesionales (
                        tenant_id, nombre, activo,
                        dias_descanso_semana, horario_inicio_jornada, horario_fin_jornada
                    )
                    VALUES (%s, %s, TRUE, %s, %s, %s)
                    RETURNING id, nombre;
                    """,
                    (tenant_id, nombre[:120], dias_descanso, h_ini, h_fin),
                )
                prof_id, prof_nombre = cur.fetchone()
                cur.execute(
                    """
                    UPDATE tenants
                    SET tiene_multiples_profesionales = TRUE,
                        modo_asignacion = COALESCE(NULLIF(%s, ''), modo_asignacion)
                    WHERE id = %s;
                    """,
                    (modo, tenant_id),
                )
        return jsonify({"ok": True, "profesional_id": int(prof_id), "nombre": prof_nombre})
    finally:
        conn.close()


@equipo_bp.route("/negocio/<int:tenant_id>/equipo/<int:profesional_id>/estado", methods=["POST"])
def api_estado_profesional(tenant_id: int, profesional_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    data = _leer_payload()
    activo = bool(data.get("activo", True))

    conn = _conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE profesionales
                    SET activo = %s
                    WHERE id = %s AND tenant_id = %s
                    RETURNING id, activo;
                    """,
                    (activo, int(profesional_id), int(tenant_id)),
                )
                row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "error": "profesional_no_encontrado"}), 404
        return jsonify({"ok": True, "profesional_id": int(row[0]), "activo": bool(row[1])})
    finally:
        conn.close()


@equipo_bp.route("/negocio/<int:tenant_id>/equipo/modo", methods=["POST"])
def api_modo_equipo(tenant_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    data = _leer_payload()
    modo = (str(data.get("modo_asignacion") or "")).strip()
    if modo not in ("balanceo_automatico", "seleccion_cliente"):
        return jsonify({"ok": False, "error": "modo_invalido"}), 400
    tiene_multi = bool(data.get("tiene_multiples_profesionales", True))

    conn = _conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE tenants
                    SET tiene_multiples_profesionales = %s,
                        modo_asignacion = %s
                    WHERE id = %s;
                    """,
                    (tiene_multi, modo, int(tenant_id)),
                )
        return jsonify({"ok": True, "tiene_multiples_profesionales": tiene_multi, "modo_asignacion": modo})
    finally:
        conn.close()


@equipo_bp.route("/negocio/<int:tenant_id>/equipo/<int:profesional_id>/descanso-semanal", methods=["POST"])
def api_descanso_semanal(tenant_id: int, profesional_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    data = _leer_payload()
    res = configurar_descanso_semanal_profesional(
        tenant_id=tenant_id,
        profesional_id=profesional_id,
        dias_semana=data.get("dias_semana", ""),
        horario_inicio=str(data.get("horario_inicio", "08:00")),
        horario_fin=str(data.get("horario_fin", "19:00")),
    )
    return jsonify(res), (200 if res.get("ok") else 400)


@equipo_bp.route("/negocio/<int:tenant_id>/equipo/<int:profesional_id>/descanso-puntual", methods=["POST"])
def api_descanso_puntual(tenant_id: int, profesional_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    data = _leer_payload()
    fecha_str = (data.get("fecha") or "").strip()
    try:
        fecha_obj = date.fromisoformat(fecha_str)
    except ValueError:
        return jsonify({"ok": False, "error": "fecha_invalida"}), 400
    motivo = str(data.get("motivo") or "descanso")
    res = registrar_descanso_puntual_profesional(tenant_id, profesional_id, fecha_obj, motivo)
    return jsonify(res), (200 if res.get("ok") else 400)


@equipo_bp.route("/negocio/<int:tenant_id>/equipo/walk-in", methods=["POST"])
def api_walk_in(tenant_id: int):
    if not _autorizado(tenant_id):
        return jsonify({"ok": False, "error": "no_autorizado"}), 401
    data = _leer_payload()
    try:
        profesional_id = int(data.get("profesional_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "profesional_id_requerido"}), 400

    servicio_nombre = (str(data.get("servicio_nombre") or "Servicio rápido")).strip()
    duracion_min = int(data.get("duracion_min") or 30)
    monto = float(data.get("monto") or 0)
    fecha_str = (str(data.get("fecha") or "")).strip()
    try:
        fecha_obj = date.fromisoformat(fecha_str) if fecha_str else _fecha_bogota_hoy()
    except ValueError:
        return jsonify({"ok": False, "error": "fecha_invalida"}), 400

    res = registrar_atencion_sin_cita(
        tenant_id=tenant_id,
        profesional_id=profesional_id,
        servicio_nombre=servicio_nombre,
        duracion_min=duracion_min,
        monto=monto,
        fecha_objetivo=fecha_obj,
    )
    return jsonify(res), (200 if res.get("ok") else 400)
