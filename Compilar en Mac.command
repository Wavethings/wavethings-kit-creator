#!/bin/bash
# Compila Wavethings Kit Creator como app de macOS (con pywebview + PyInstaller) y la deja en ./App
# Doble clic para ejecutarlo. Todo queda en build-mac/ (entorno virtual y registro) y App/.
cd "$(dirname "$0")" || exit 1
LOG="build-mac/compilacion.log"
mkdir -p build-mac App
: > "$LOG"
say() { printf '\n\033[1m==> %s\033[0m\n' "$1" | tee -a "$LOG"; }
fail() { printf '\n\033[31m%s\033[0m\nDetalles en %s\n' "$1" "$LOG"; read -r -p "Pulsa Intro para cerrar. " _; exit 1; }
run() { "$@" >> "$LOG" 2>&1; }

say "Comprobando Python"
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || fail "No encuentro Python 3.9 o superior. Instala las herramientas de Apple con: xcode-select --install"
echo "Usando $($PY --version) en $PY" | tee -a "$LOG"

say "Preparando el entorno (la primera vez tarda unos minutos)"
[ -d build-mac/venv ] || run "$PY" -m venv build-mac/venv || fail "No se pudo crear el entorno virtual."
VPY=build-mac/venv/bin/python
run "$VPY" -m pip install --upgrade pip || fail "Falló la actualización de pip (¿hay conexión a internet?)."
run "$VPY" -m pip install -r requirements-desktop.txt || fail "Falló la instalación de las dependencias."

say "Pasando los tests"
"$VPY" -m unittest discover -s tests >> "$LOG" 2>&1 || fail "Algún test ha fallado."

say "Creando el icono"
rm -rf build-mac/icon.iconset && mkdir -p build-mac/icon.iconset
for s in 16 32 64 128 256 512; do
  run sips -z $s $s assets/icon.png --out "build-mac/icon.iconset/icon_${s}x${s}.png" || fail "No se pudo crear el icono."
  run sips -z $((s*2)) $((s*2)) assets/icon.png --out "build-mac/icon.iconset/icon_${s}x${s}@2x.png" || fail "No se pudo crear el icono."
done
run iconutil -c icns build-mac/icon.iconset -o build-mac/icon.icns || fail "No se pudo crear el icono."

say "Compilando la app"
rm -rf build-mac/dist build-mac/work
run "$VPY" -m PyInstaller --noconfirm --windowed --name "Wavethings Kit Creator" \
  --icon "$PWD/build-mac/icon.icns" --paths "$PWD" --hidden-import paramiko \
  --osx-bundle-identifier com.wavethings.kitcreator \
  --distpath "$PWD/build-mac/dist" --workpath "$PWD/build-mac/work" --specpath "$PWD/build-mac" \
  "$PWD/desktop/app.py" || fail "Falló la compilación."

say "Comprobando la app compilada"
APP="build-mac/dist/Wavethings Kit Creator.app"
"$APP/Contents/MacOS/Wavethings Kit Creator" --selftest >> "$LOG" 2>&1 || fail "La app compilada no arranca bien."

say "Firmando para este Mac"
# Documents/iCloud añaden atributos de Finder a los archivos y codesign no firma con ellos: se limpian antes
APP="build-mac/dist/Wavethings Kit Creator.app"
run xattr -cr "$APP" || fail "No se pudieron limpiar los atributos de la app."
run codesign --force --deep --sign - "$APP" || fail "Falló la firma."
rm -rf "App/Wavethings Kit Creator.app"
run ditto --noextattr --norsrc --noqtn "$APP" "App/Wavethings Kit Creator.app" || fail "No se pudo copiar la app a la carpeta App."
run xattr -cr "App/Wavethings Kit Creator.app"
run codesign --verify --deep --strict "App/Wavethings Kit Creator.app" || fail "La firma de la app copiada no es válida."

say "Listo: App/Wavethings Kit Creator.app"
open App
open "App/Wavethings Kit Creator.app"
