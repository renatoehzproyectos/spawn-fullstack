# Spawnfile + Overture Terrain Builder

Proyecto inicial desplegable con:
- `frontend/`: interfaz estática para Vercel (Three.js, visor GLB y controles).
- `backend/`: API FastAPI para Render.
- Generación de un tile XYZ por trabajo (`z` configurable), combinando capas Spawnfile, edificios Overture y elevación Terrarium.
- Exportación y validación GLB.

## Importante: alcance de esta versión
Esta entrega es una primera versión funcional de un tile por generación. El control de zoom cambia el tamaño geográfico del tile; todavía no genera mosaicos de varios tiles ni promete cobertura topográfica de precisión de ingeniería. Las alturas de edificios sin `num_floors` son estimadas. El DEM Terrarium es un modelo global de elevación, no un levantamiento LiDAR.

El backend consulta Overture mediante DuckDB sobre GeoParquet remoto. La primera generación puede tardar porque Render debe instalar dependencias y descargar los datos necesarios.

## 1. Subir a GitHub
1. Descomprime el ZIP.
2. Crea un repositorio GitHub vacío.
3. Sube el contenido de esta carpeta conservando `frontend/` y `backend/`.

## 2. Desplegar backend en Render
1. En Render crea un **New + → Web Service** y conecta el repositorio.
2. En **Root Directory** escribe `backend`.
3. Runtime: Python.
4. Build Command: `pip install -r requirements.txt`
5. Start Command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
6. Plan recomendado para pruebas: instancia con suficiente RAM. El plan gratuito puede dormir y quedarse corto en memoria para consultas pesadas.
7. Copia la URL HTTPS que Render asigne, por ejemplo `https://TU-SERVICIO.onrender.com`.

## 3. Desplegar frontend en Vercel
1. En Vercel importa el mismo repositorio.
2. En **Root Directory** elige `frontend`.
3. Framework Preset: Other.
4. Build Command: dejar vacío.
5. Output Directory: `.`.
6. Deploy.
7. Al abrir la web, pega la URL HTTPS de Render en el campo **Backend API URL**. Si quieres dejarla guardada en el proyecto, edita `frontend/config.js`, asigna la URL a `API_BASE` y vuelve a subir ese cambio a GitHub.

## 4. Uso
1. Abre la web.
2. Introduce latitud y longitud decimal.
3. Elige zoom XYZ (14 reproduce una escala similar a la prueba de Villa Alemana/Valparaíso).
4. Pulsa **Generar GLB**.
5. Espera a que el trabajo termine.
6. Pulsa **Ver GLB** o **Descargar GLB**.

## 5. Límites y notas
- Esta versión genera un tile por solicitud, no una cuadrícula multi-tile.
- Render puede suspender procesos en planes gratuitos; no cierres la página mientras se genera.
- Los resultados se guardan en el almacenamiento temporal del servicio. Descarga el GLB al terminar.
- Las fuentes externas pueden cambiar sus endpoints, releases o políticas.
- No se incluye token privado: las fuentes utilizadas son públicas.
- Para procesar áreas grandes, usa un servicio con RAM/CPU y almacenamiento persistente adecuados.
