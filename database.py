import os
import psycopg2


def conectar():
    try:
        DATABASE_URL = os.getenv("DATABASE_URL")

        if not DATABASE_URL:
            raise Exception("❌ DATABASE_URL no existe")

        conn = psycopg2.connect(DATABASE_URL)

        print("✅ Conectado a PostgreSQL")

        return conn

    except Exception as e:
        print("❌ ERROR CONEXIÓN DB:", e)
        raise e


# =========================
# 🔥 LIMPIAR TEXTO
# =========================
def limpiar(texto):
    if not texto:
        return ""

    return texto.strip().lower()


# =========================
# 🔥 NORMALIZAR NUMERO
# =========================
def normalizar_numero(numero):
    if not numero:
        return ""

    return (
        str(numero)
        .replace("whatsapp:", "")
        .replace("+", "")
        .replace(" ", "")
        .strip()
    )


# =========================
# 🔥 RESOLVER NEGOCIO
# =========================
def obtener_negocio_por_numero_destino(numero_destino):
    numero = normalizar_numero(numero_destino)
    if not numero:
        return None

    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT id, name, tipo, whatsapp_number, active
            FROM businesses
            WHERE whatsapp_number = %s
            AND active = TRUE
            LIMIT 1
        """, (numero,))
        fila = cursor.fetchone()

        if fila:
            return {
                "id": fila[0],
                "business_id": fila[0],
                "name": fila[1],
                "tipo": fila[2],
                "whatsapp_number": fila[3],
                "active": fila[4],
            }

        cursor.execute("""
            SELECT id, numero, en_uso
            FROM numeros_twilio
            WHERE numero = %s
            LIMIT 1
        """, (numero,))
        nt = cursor.fetchone()

        if nt:
            return {
                "id": None,
                "business_id": None,
                "name": None,
                "tipo": numero,
                "whatsapp_number": nt[1],
                "active": True,
            }

        return None
    finally:
        conn.close()


def obtener_negocio_por_id(business_id):
    if not business_id:
        return None

    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT id, name, tipo, whatsapp_number, active
            FROM businesses
            WHERE id = %s
            LIMIT 1
        """, (business_id,))
        fila = cursor.fetchone()

        if not fila:
            return None

        return {
            "id": fila[0],
            "business_id": fila[0],
            "name": fila[1],
            "tipo": fila[2],
            "whatsapp_number": fila[3],
            "active": fila[4],
        }
    finally:
        conn.close()


# =========================
# 🔥 INIT DB
# =========================
def init_db():
    conn = conectar()
    cursor = conn.cursor()

    try:
        # =========================
        # 🔥 NEGOCIOS (MULTINEGOCIO)
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS businesses (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            tipo TEXT NOT NULL,
            whatsapp_number TEXT UNIQUE NOT NULL,
            active BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # =========================
        # 🔥 USUARIOS
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id SERIAL PRIMARY KEY,
            numero TEXT,
            mensaje TEXT,
            tipo TEXT,
            fecha TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # =========================
        # 🔥 CLIENTES
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS clientes (
            id SERIAL PRIMARY KEY,
            numero TEXT,
            tipo TEXT
        )
        """)

        try:
            cursor.execute("""
                ALTER TABLE clientes
                DROP CONSTRAINT IF EXISTS clientes_numero_key
            """)
        except Exception:
            conn.rollback()
            cursor = conn.cursor()

        # =========================
        # 🔥 RESPUESTAS
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS respuestas (
            id SERIAL PRIMARY KEY,
            tipo TEXT,
            palabra TEXT,
            respuesta TEXT
        )
        """)

        # =========================
        # 🔥 CUENTAS
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS cuentas (
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE,
            password TEXT,
            tipo TEXT
        )
        """)

        try:
            cursor.execute("""
                ALTER TABLE cuentas
                ADD COLUMN numero_cliente TEXT
            """)
        except Exception:
            conn.rollback()
            cursor = conn.cursor()

        # =========================
        # 🔥 NUMEROS TWILIO
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS numeros_twilio (
            id SERIAL PRIMARY KEY,
            numero TEXT UNIQUE,
            en_uso BOOLEAN DEFAULT FALSE
        )
        """)

        # =========================
        # 🔥 CITAS
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS citas (
            id SERIAL PRIMARY KEY,
            cliente TEXT,
            negocio TEXT,
            fecha TEXT,
            estado TEXT DEFAULT 'pendiente',
            creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # =========================
        # 🔥 ESTADOS
        # =========================
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS estados (
            numero TEXT PRIMARY KEY,
            estado TEXT
        )
        """)

        # =========================
        # 🔥 COLUMNAS E INDICES MULTINEGOCIO
        # =========================
        for tabla in ("usuarios", "clientes", "respuestas", "citas", "estados", "cuentas"):
            cursor.execute(f"""
                ALTER TABLE {tabla}
                ADD COLUMN IF NOT EXISTS business_id INTEGER REFERENCES businesses(id)
            """)

        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_clientes_business_numero
            ON clientes(business_id, numero)
        """)
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_estados_business_numero
            ON estados(business_id, numero)
        """)

        conn.commit()
        print("✅ DB OK")

    except Exception as e:
        conn.rollback()
        print("❌ ERROR init_db:", e)

    finally:
        conn.close()


# =========================
# 🔥 GUARDAR MENSAJE
# =========================
def guardar_usuario(numero, mensaje, tipo, business_id=None):
    numero = normalizar_numero(numero)
    tipo = normalizar_numero(tipo)

    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            INSERT INTO usuarios (
                numero,
                mensaje,
                tipo,
                business_id
            )
            VALUES (%s, %s, %s, %s)
        """, (
            numero,
            mensaje,
            tipo,
            business_id
        ))
        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 REGISTRAR CLIENTE
# =========================
def registrar_cliente(numero, tipo, business_id=None):
    numero = normalizar_numero(numero)
    tipo = normalizar_numero(tipo)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                INSERT INTO clientes (
                    numero,
                    tipo,
                    business_id
                )
                VALUES (%s, %s, %s)

                ON CONFLICT (business_id, numero)

                DO UPDATE SET
                    tipo = EXCLUDED.tipo
            """, (
                numero,
                tipo,
                business_id
            ))
        else:
            cursor.execute("""
                SELECT id
                FROM clientes
                WHERE numero = %s
                AND business_id IS NULL
                LIMIT 1
            """, (numero,))
            existente = cursor.fetchone()

            if existente:
                cursor.execute("""
                    UPDATE clientes
                    SET tipo = %s
                    WHERE id = %s
                """, (tipo, existente[0]))
            else:
                cursor.execute("""
                    INSERT INTO clientes (
                        numero,
                        tipo,
                        business_id
                    )
                    VALUES (%s, %s, NULL)
                """, (
                    numero,
                    tipo
                ))

        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 GUARDAR RESPUESTA
# =========================
def guardar_respuesta(tipo, palabra, respuesta, business_id=None):
    tipo = normalizar_numero(tipo)
    palabra = limpiar(palabra)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT id
                FROM respuestas
                WHERE business_id = %s
                AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
                LIMIT 1
            """, (
                business_id,
                palabra
            ))
        else:
            cursor.execute("""
                SELECT id
                FROM respuestas
                WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
                LIMIT 1
            """, (
                tipo,
                palabra
            ))

        existe = cursor.fetchone()

        if existe:
            cursor.execute("""
                UPDATE respuestas
                SET respuesta = %s,
                    tipo = COALESCE(NULLIF(tipo, ''), %s)
                WHERE id = %s
            """, (
                respuesta,
                tipo,
                existe[0]
            ))
        else:
            cursor.execute("""
                INSERT INTO respuestas (
                    tipo,
                    palabra,
                    respuesta,
                    business_id
                )
                VALUES (%s, %s, %s, %s)
            """, (
                tipo,
                palabra,
                respuesta,
                business_id
            ))

        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 OBTENER RESPUESTA
# =========================
def obtener_respuesta(tipo, mensaje, business_id=None):
    tipo = normalizar_numero(tipo)
    mensaje = limpiar(mensaje)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT respuesta
                FROM respuestas
                WHERE business_id = %s
                AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
                LIMIT 1
            """, (
                business_id,
                mensaje
            ))
            resultado = cursor.fetchone()

            if not resultado:
                cursor.execute("""
                    SELECT respuesta
                    FROM respuestas
                    WHERE business_id = %s
                    AND %s ILIKE '%%' || palabra || '%%'
                    ORDER BY LENGTH(palabra) DESC
                    LIMIT 1
                """, (
                    business_id,
                    mensaje
                ))
                resultado = cursor.fetchone()

            if not resultado and tipo:
                cursor.execute("""
                    SELECT respuesta
                    FROM respuestas
                    WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                    AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
                    LIMIT 1
                """, (
                    tipo,
                    mensaje
                ))
                resultado = cursor.fetchone()
        else:
            cursor.execute("""
                SELECT respuesta
                FROM respuestas
                WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
                LIMIT 1
            """, (
                tipo,
                mensaje
            ))
            resultado = cursor.fetchone()

            if not resultado:
                cursor.execute("""
                    SELECT respuesta
                    FROM respuestas
                    WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                    AND %s ILIKE '%%' || palabra || '%%'
                    ORDER BY LENGTH(palabra) DESC
                    LIMIT 1
                """, (
                    tipo,
                    mensaje
                ))
                resultado = cursor.fetchone()

        return resultado[0] if resultado else None
    finally:
        conn.close()


# =========================
# 🔥 GUARDAR CITA
# =========================
def guardar_cita(cliente, negocio, fecha, business_id=None):
    cliente = normalizar_numero(cliente)
    negocio = normalizar_numero(negocio)

    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            INSERT INTO citas (
                cliente,
                negocio,
                fecha,
                business_id
            )
            VALUES (%s, %s, %s, %s)
        """, (
            cliente,
            negocio,
            fecha,
            business_id
        ))
        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 GUARDAR ESTADO
# =========================
def guardar_estado(numero, estado, business_id=None):
    numero = normalizar_numero(numero)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                INSERT INTO estados (
                    numero,
                    estado,
                    business_id
                )
                VALUES (%s, %s, %s)

                ON CONFLICT (business_id, numero)

                DO UPDATE SET
                    estado = EXCLUDED.estado
            """, (
                numero,
                estado,
                business_id
            ))
        else:
            cursor.execute("""
                INSERT INTO estados (
                    numero,
                    estado
                )
                VALUES (%s, %s)

                ON CONFLICT (numero)

                DO UPDATE SET
                    estado = EXCLUDED.estado
            """, (
                numero,
                estado
            ))

        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 OBTENER ESTADO
# =========================
def obtener_estado(numero, business_id=None):
    numero = normalizar_numero(numero)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT estado
                FROM estados
                WHERE business_id = %s
                AND numero = %s
                LIMIT 1
            """, (business_id, numero))
        else:
            cursor.execute("""
                SELECT estado
                FROM estados
                WHERE numero = %s
                LIMIT 1
            """, (numero,))

        r = cursor.fetchone()
        return r[0] if r else None
    finally:
        conn.close()


# =========================
# 🔥 OBTENER RESPUESTAS
# =========================
def obtener_respuestas(tipo, business_id=None):
    tipo = normalizar_numero(tipo)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT palabra, respuesta
                FROM respuestas
                WHERE business_id = %s
                ORDER BY palabra ASC
            """, (business_id,))
        else:
            cursor.execute("""
                SELECT palabra, respuesta
                FROM respuestas
                WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                ORDER BY palabra ASC
            """, (tipo,))

        return cursor.fetchall()
    finally:
        conn.close()


# =========================
# 🔥 ELIMINAR RESPUESTA
# =========================
def eliminar_respuesta(tipo, palabra, business_id=None):
    tipo = normalizar_numero(tipo)
    palabra = limpiar(palabra)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                DELETE FROM respuestas
                WHERE business_id = %s
                AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
            """, (
                business_id,
                palabra
            ))
        else:
            cursor.execute("""
                DELETE FROM respuestas
                WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                AND TRIM(LOWER(palabra)) = TRIM(LOWER(%s))
            """, (
                tipo,
                palabra
            ))

        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 NUMERO DISPONIBLE
# =========================
def obtener_numero_disponible():
    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT numero
            FROM numeros_twilio
            WHERE en_uso = FALSE
            LIMIT 1
        """)

        resultado = cursor.fetchone()

        if not resultado:
            return None

        numero = normalizar_numero(resultado[0])

        cursor.execute("""
            UPDATE numeros_twilio
            SET en_uso = TRUE
            WHERE numero = %s
        """, (numero,))

        conn.commit()
        return numero
    finally:
        conn.close()


# =========================
# 🔥 VALIDAR USUARIO
# =========================
def validar_usuario(username, password):
    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT tipo
            FROM cuentas
            WHERE username = %s
            AND password = %s
            LIMIT 1
        """, (
            username,
            password
        ))

        r = cursor.fetchone()
        return r[0] if r else None
    finally:
        conn.close()


# =========================
# 🔥 CREAR CUENTA
# =========================
def crear_cuenta(
    username,
    password,
    numero_twilio,
    numero_cliente=None,
    business_id=None
):
    numero_twilio = normalizar_numero(numero_twilio)
    numero_cliente = normalizar_numero(numero_cliente)

    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            INSERT INTO cuentas (
                username,
                password,
                tipo,
                numero_cliente,
                business_id
            )
            VALUES (%s, %s, %s, %s, %s)

            ON CONFLICT (username)

            DO UPDATE SET
                password = EXCLUDED.password,
                tipo = EXCLUDED.tipo,
                numero_cliente = EXCLUDED.numero_cliente,
                business_id = COALESCE(EXCLUDED.business_id, cuentas.business_id)
        """, (
            username,
            password,
            numero_twilio,
            numero_cliente,
            business_id
        ))

        conn.commit()
    finally:
        conn.close()


# =========================
# 🔥 ELIMINAR CLIENTE
# =========================
def eliminar_cliente(username):
    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT tipo
            FROM cuentas
            WHERE username = %s
            LIMIT 1
        """, (username,))

        resultado = cursor.fetchone()

        if not resultado:
            return False

        numero = normalizar_numero(resultado[0])

        cursor.execute("""
            UPDATE numeros_twilio
            SET en_uso = FALSE
            WHERE numero = %s
        """, (numero,))

        cursor.execute("""
            DELETE FROM cuentas
            WHERE username = %s
        """, (username,))

        conn.commit()
        return True
    finally:
        conn.close()


# =========================
# 🔥 OBTENER NEGOCIO
# =========================
def obtener_negocio_por_cliente(numero_cliente, business_id=None):
    numero_cliente = normalizar_numero(numero_cliente)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT tipo
                FROM clientes
                WHERE business_id = %s
                AND numero = %s
                LIMIT 1
            """, (business_id, numero_cliente))
        else:
            cursor.execute("""
                SELECT tipo
                FROM clientes
                WHERE numero = %s
                LIMIT 1
            """, (numero_cliente,))

        r = cursor.fetchone()

        if r:
            return r[0]

        if business_id is not None:
            cursor.execute("""
                SELECT tipo
                FROM cuentas
                WHERE business_id = %s
                AND numero_cliente = %s
                LIMIT 1
            """, (business_id, numero_cliente))
        else:
            cursor.execute("""
                SELECT tipo
                FROM cuentas
                WHERE numero_cliente = %s
                LIMIT 1
            """, (numero_cliente,))

        r = cursor.fetchone()
        return r[0] if r else None
    finally:
        conn.close()


# =========================
# 🔥 OBTENER CLIENTES
# =========================
def obtener_clientes(tipo, business_id=None):
    tipo = normalizar_numero(tipo)

    conn = conectar()
    cursor = conn.cursor()

    try:
        if business_id is not None:
            cursor.execute("""
                SELECT numero
                FROM clientes
                WHERE business_id = %s
                ORDER BY id DESC
            """, (business_id,))
        else:
            cursor.execute("""
                SELECT numero
                FROM clientes
                WHERE TRIM(LOWER(tipo)) = TRIM(LOWER(%s))
                ORDER BY id DESC
            """, (tipo,))

        return cursor.fetchall()
    finally:
        conn.close()
