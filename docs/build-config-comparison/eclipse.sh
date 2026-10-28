#!/bin/sh
# Have Eclipse CDT generate the makefiles for every configuration of every project, without building
# anything: a 'make' on PATH that only dry runs stands in for the real one. The projects are copied (the
# files git tracks) to $COMPARE_DIR/eclipse/projects first, so that Eclipse cannot touch the checkout.
set -eu

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${COMPARE_DIR:-$ROOT/build/config-comparison}/eclipse
ECLIPSE_RELEASE=${ECLIPSE_RELEASE:-2026-03}
mkdir -p "$OUT"

if [ ! -x "$OUT/eclipse/eclipse" ]; then
    echo "Downloading Eclipse IDE for C/C++ Developers $ECLIPSE_RELEASE"
    curl -fsSL "https://download.eclipse.org/technology/epp/downloads/release/$ECLIPSE_RELEASE/R/eclipse-cpp-$ECLIPSE_RELEASE-R-linux-gtk-$(uname -m).tar.gz" \
        | tar xz -C "$OUT"
fi

rm -rf "$OUT/projects" "$OUT/workspace"
for d in src/Duet3Bootloader src/Duet3Expansion src/DuetIAP src/RepRapFirmware lib/CANlib lib/CoreN2G \
         lib/FreeRTOS lib/LibMbedTls lib/LibTinyusb lib/Qfplib-M0-full lib/RRFLibraries; do
    mkdir -p "$OUT/projects/$(basename $d)"
    (cd "$ROOT/$d" && git ls-files -z --recurse-submodules | rsync -a --from0 --files-from=- . "$OUT/projects/$(basename $d)/")
done
# Upstream mbedTLS's own Eclipse projects need the GNU MCU Eclipse plugin and are not part of the build
find "$OUT/projects/LibMbedTls" -mindepth 2 \( -name .project -o -name .cproject \) -delete

mkdir -p "$OUT/shim"
printf '#!/bin/sh\nexec /usr/bin/make -n "$@"\n' > "$OUT/shim/make"
chmod +x "$OUT/shim/make"

# The projects' toolchain path option is ${ArmGccPath}
ArmGccPath=$(dirname "$(command -v arm-none-eabi-gcc)")
export ArmGccPath
PATH="$OUT/shim:$PATH"
headless() {
    "$OUT/eclipse/eclipse" -nosplash -application org.eclipse.cdt.managedbuilder.core.headlessbuild \
        -data "$OUT/workspace" -no-indexer "$@"
}
headless -importAll "$OUT/projects" > "$OUT/import.log" 2>&1
# One project at a time, so that a configuration Eclipse cannot load does not stop the rest
for p in CANlib CoreN2G FreeRTOS LibMbedTls LibTinyusb Qfplib-M0-full RRFLibraries \
         Duet3Bootloader Duet3Expansion DuetIAP RepRapFirmware; do
    headless -build "$p/.*" > "$OUT/build-$p.log" 2>&1 || echo "$p: Eclipse exited with $? (see $OUT/build-$p.log)"
    echo "$p: $(grep -c 'Build of configuration' "$OUT/build-$p.log") configurations"
done
