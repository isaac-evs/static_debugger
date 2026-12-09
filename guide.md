# Guía rápida: cómo usar AbinDebugger

Esta guía explica cómo usar la aplicación paso a paso, sin necesidad de
saber programar.

## 1. Descargar la aplicación

1. Abre tu navegador web y entra a este enlace:
   [https://github.com/isaac-evs/static_debugger](https://github.com/isaac-evs/static_debugger)
2. En la página que se abre, busca en la columna de la derecha una sección que dice **Releases**.
3. Haz clic en la versión que tenga una etiqueta verde que dice **Latest** (la versión más reciente).
4. Ve hacia abajo hasta encontrar la sección **Assets**.
5. Haz clic para descargar el archivo `.zip` que corresponda a tu computadora:
   - Si usas **Mac**, descarga el archivo que dice `AbinDebugger-macOS.zip` (o similar).
   - Si usas **Windows**, descarga el archivo que dice `AbinDebugger-Windows.zip`.

## 2. Abrir la aplicación

**En Mac:** haz doble clic en `AbinDebugger.app`.

La primera vez, macOS mostrará un aviso diciendo que no puede verificar
quién hizo la aplicación. Esto es normal (no está firmada digitalmente).
Para abrirla:
1. Haz clic derecho (o Ctrl+clic) sobre `AbinDebugger.app`.
2. Elige **Abrir**.
3. Vuelve a hacer clic en **Abrir** en el cuadro que aparece.

Solo necesitas hacer esto la primera vez.

**En Windows:**
Antes de extraer el archivo `.zip` que descargaste, debes desbloquearlo para evitar errores de seguridad al abrir la aplicación:
1. Haz clic derecho sobre el archivo `.zip` descargado y selecciona **Propiedades**.
2. En la pestaña **General**, busca la sección de Seguridad en la parte inferior y marca la casilla **Desbloquear**.
3. Haz clic en **Aplicar** y luego en **Aceptar**.
4. Ahora, extrae el archivo `.zip`.

Entra a la carpeta `AbinDebugger` extraída y haz doble clic en `AbinDebugger.exe`.

Windows también mostrará un aviso de seguridad la primera vez ("Windows
protegió su PC"). Haz clic en **Más información** y luego en **Ejecutar
de todas formas**.

Se abrirá una ventana con el programa. No necesitas instalar nada más.

## 3. Elegir qué revisar

En la ventana verás tres listas desplegables:

1. **Model** — el archivo con la función que tiene el error.
2. **Tests** — el archivo con los casos de prueba (ejemplos de entradas
   y el resultado que deberían dar).
3. **Function** — el nombre de la función a revisar. Esta lista se
   llena automáticamente según el archivo elegido en "Model".

Si es tu primera vez, deja los valores que aparecen por defecto — son
un ejemplo incluido para probar.

## 4. Ejecutar

Haz clic en el botón **Run debugger**.

Del lado derecho aparecerá el progreso en vivo, como una consola de
texto: qué se está probando, qué líneas parecen sospechosas, y qué
cambios se están intentando.

Al terminar, verás uno de estos tres resultados:

- **SUCCESSFUL REPAIR** — encontró un arreglo. Se muestra el código
  corregido.
- **NO DEFECT FOUND** — el código ya pasaba todas las pruebas, no había
  nada que arreglar.
- **UNABLE TO REPAIR** — no logró encontrar un arreglo con los intentos
  disponibles.

Ninguno de estos resultados es un error del programa — son,
simplemente, lo que encontró.

## 5. Generar casos de prueba con IA (opcional)

Si no tienes un archivo de pruebas, la aplicación puede crear uno por
ti usando inteligencia artificial (Claude, ChatGPT o Gemini).

1. En la parte inferior izquierda de la ventana, junto a "AI-generated test cases", escribe cuántos casos de prueba quieres que genere la IA (por ejemplo, `5`).
2. Haz clic en el botón **Configure…** que está al lado.
3. Se abrirá una pequeña ventana. En la lista desplegable, elige el proveedor de IA que prefieras (Claude, ChatGPT o Gemini).
4. En el campo de texto que dice "API Key", pega tu llave o token de acceso (proporcionado por ese servicio).
5. Haz clic en el botón **Save** para guardar el token en la interfaz. (Nota: el token solo se conserva mientras mantengas la aplicación abierta y nunca se comparte con terceros).
6. Finalmente, haz clic en **Run debugger** en la ventana principal como de costumbre.
7. En cuanto la IA termina de generar los casos, aparece un panel
   **AI-generated test cases** con una tabla de todos los casos creados.
   Haz clic en **Download CSV** para guardarlos en tu computadora (el
   archivo tiene el mismo formato que los archivos de prueba incluidos,
   así que puedes reutilizarlo después).

Si no tienes una llave de API a mano, deja el número en `0` y usa la
aplicación sin esta función — el resto funciona igual.

## 6. Ver y descargar los resultados

Cuando la ejecución termina, aparece un panel de **Results** con:

- El estado final (reparado, sin defectos, o no reparado).
- Cuántas pruebas pasaban antes y cuántas pasan después.
- Cuántos intentos hizo y cuánto tiempo tardó.

Haz clic en **Download results (CSV)** para guardar una tabla con el
detalle de cada prueba (antes/después) en tu computadora.

Si el programa se reparó, también aparece un panel **Repaired program**
que muestra el programa corregido por separado. Haz clic en
**Download .py** para guardarlo como archivo (por ejemplo,
`Middle_repaired.py`). El archivo contiene todo el programa; solo se
corrige la función que elegiste. Nota: el programa se regenera desde
su estructura interna, así que los comentarios del archivo original no
se conservan.

## 7. Ver qué líneas son sospechosas

En cuanto empieza la ejecución aparece el panel **Suspicious lines**: muestra
el programa y colorea de rojo las líneas que el sistema sospecha que tienen el
error (más oscuro = más sospechosa). Las etiquetas **#1**, **#2** y **#3** marcan
las primeras líneas que intentará corregir. Dos líneas pueden tener el mismo
color; el número solo indica el orden en que se prueban. Los números de línea
corresponden al programa "normalizado" (sin comentarios), así que pueden no
coincidir con los de tu archivo original.

## 8. Enseñarle más patrones (opcional)

El sistema aprende de una base de datos de correcciones reales. Para ampliarla:

1. En **Pattern database**, haz clic en **Mine more…**.
2. Escribe un repositorio de GitHub (por ejemplo, `psf/requests`) y haz clic en
   **Start mining**.
3. Espera: el progreso aparece en la consola. Los repositorios grandes pueden
   tardar varios minutos. Con **Abort** se cancela y no se guarda nada.

Necesitas tener **Git** instalado (https://git-scm.com/downloads) y conexión a
internet. Los patrones nuevos se guardan aparte y se usan en las siguientes
ejecuciones; la base de datos original no se modifica.

## 9. Copiar la salida

Si quieres copiar todo el texto de la consola (por ejemplo, para
compartirlo), haz clic en el botón **Copy** que está arriba del panel
de salida en vivo.

## ¿Algo no funciona?

- Si el programa no encuentra una función, revisa que elegiste el
  archivo correcto en "Model" antes de elegir la función.
- Si la generación con IA falla, revisa que la llave de API sea
  correcta y tenga crédito disponible con ese proveedor.
- Cualquier otro error se muestra directamente en el panel de salida en
  vivo, en rojo.
