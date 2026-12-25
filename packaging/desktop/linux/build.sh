#!/bin/bash
# Package the same already-populated private runtime for apt and for ordinary users.
set -euo pipefail
umask 022
fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $# == 5 ]] || fail 'Expected PAYLOAD OUTPUT STEM EDITION VERSION'
scripts=$(dirname "$(readlink -f -- "$0")")
repo=$(realpath "$scripts/../../..")
payload=$(realpath -- "$1")
mkdir -p -- "$2"
output=$(realpath -- "$2")
stem=$3
version=$5
[[ $stem =~ ^[a-zA-Z0-9][a-zA-Z0-9._+-]*$ ]] || fail 'Invalid release filename'
[[ $version =~ ^[0-9][A-Za-z0-9.+~]*$ ]] || fail 'Invalid release version'
case $4 in
    main)   package=chemrefine-desktop;        title=ChemRefine ;;
    python) package=chemrefine-desktop-python; title='ChemRefine (Python)' ;;
    *) fail 'Expected main or python edition' ;;
esac
[[ $(dpkg --print-architecture) == amd64 ]] || fail 'Use an Ubuntu amd64 builder'
[[ -x $payload/python/bin/python3 && -f $payload/launch.py ]] || fail 'Missing private runtime'
# Keep pre-releases below the final release in apt. Rebuilding a development
# version on GitHub should still allow the user to upgrade to the new package.
deb_version=$(printf '%s\n' "$version" | sed -E 's/\.?(dev|a|b|rc)([0-9]+)$/~\1\2/')
deb_version+="-${GITHUB_RUN_NUMBER:-1}.${GITHUB_RUN_ATTEMPT:-1}"
dpkg --validate-version "$deb_version"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
deb=$work/deb
app=$deb/opt/$package
menu=$deb/usr/share/applications/$package.desktop
icon=$repo/src/chemrefine/gui/static/brand/icon-512.png
mkdir -p "$deb/DEBIAN" "$deb/usr/bin" "$deb/opt" "${menu%/*}"
cp -a -- "$payload" "$app"
chmod -R a+rX,go-w -- "$app"
install -m755 "$scripts/ChemRefine" "$app/ChemRefine"
ln -s "../../opt/$package/ChemRefine" "$deb/usr/bin/$package"
install -Dm644 "$repo/LICENSE" "$deb/usr/share/doc/$package/copyright"
install -Dm644 "$icon" "$deb/usr/share/icons/hicolor/512x512/apps/$package.png"
cat > "$work/menu.ini" <<MENU
[Desktop Entry]
Type=Application
Name=$title
Comment=Build and run computational chemistry workflows
Categories=Science;Chemistry;
Terminal=false
MENU
{
    cat "$work/menu.ini"
    printf 'Exec=/usr/bin/%s\nIcon=%s\n' "$package" "$package"
} > "$menu"
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$menu"; fi
cat > "$deb/DEBIAN/control" <<CONTROL
Package: $package
Version: $deb_version
Architecture: amd64
Maintainer: ChemRefine contributors <quac88@users.noreply.github.com>
Section: science
Priority: optional
Installed-Size: $(du -sk "$deb/opt" | cut -f1)
Depends: libc6 (>= 2.38), libgcc-s1, libstdc++6, libffi8, libgirepository-1.0-1, libglib2.0-0t64, libcairo2, libgtk-3-0t64, libwebkit2gtk-4.1-0, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, ca-certificates
Recommends: xdg-utils
Suggests: openssh-client
Homepage: https://github.com/quac88/ChemRefine
Description: $title desktop application for computational chemistry
 Prepare workflows, manage projects, and inspect results using a bundled
 Python runtime. Calculation engines are installed separately on workers.
CONTROL
dpkg-deb --build --root-owner-group -Zxz -z2 "$deb" "$work/$stem.deb"

# Make the portable directory itself the launch target, irrespective of
# whether a desktop menu entry is ever installed.
mv -- "$app" "$work/$stem"
install -m644 "$icon" "$work/$stem/icon.png"
mv -- "$work/menu.ini" "$work/$stem/menu.ini"
sed "s/@PACKAGE@/$package/g" "$scripts/install.sh" > "$work/$stem/install.sh"
chmod 755 "$work/$stem/install.sh"
tar -C "$work" --numeric-owner --owner=0 --group=0 --sort=name \
    --mtime="@${SOURCE_DATE_EPOCH:-0}" -cf - "$stem" | gzip -n -2 > "$work/$stem.tar.gz"
rm -rf -- "$work/$stem"

# Extract both artifacts into new locations. Run the launchers themselves,
# not the source checkout or the Python interpreter on the build machine.
export HOME="$work/Études H₂O"
export XDG_DATA_HOME="$HOME/data" XDG_CONFIG_HOME="$HOME/config" XDG_STATE_HOME="$HOME/state"
mkdir -p "$HOME" "$work/empty"
cd "$HOME"
dpkg-deb -x "$work/$stem.deb" "System install"
tar -xzf "$work/$stem.tar.gz"
for launcher in "$HOME/System install/usr/bin/$package" "$HOME/$stem/ChemRefine"; do
    env -i HOME="$HOME" LANG=C.UTF-8 PATH="$work/empty" PYTHONHOME=/missing \
        PYTHONPATH=/missing "$launcher" --self-test
done
"$HOME/$stem/install.sh"
shortcut="$XDG_DATA_HOME/applications/$package.desktop"
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$shortcut"; fi
installed="$HOME/.local/opt/$package"
grep -Fqx "Exec=/usr/bin/env -- \"$installed/ChemRefine\"" "$shortcut"
# An incomplete upgrade cannot displace the last working install.
mkdir broken
cp -- "$HOME/$stem/install.sh" broken/
ln -s /bin/false broken/ChemRefine
if ./broken/install.sh; then fail 'Accepted a broken upgrade'; fi
"$installed/ChemRefine" --cli --version
"$installed/install.sh" --uninstall
[[ ! -e $installed && ! -e $shortcut ]] || fail 'Uninstall left application files behind'
mv -- "$work/$stem.deb" "$work/$stem.tar.gz" "$output/"
