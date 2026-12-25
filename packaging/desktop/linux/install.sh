#!/bin/bash
# Optional per-user desktop integration. No package manager or elevated access needed.
set -euo pipefail
umask 077
fail() { printf '%s\n' "$*" >&2; exit 1; }

source_dir=$(dirname "$(readlink -f -- "$0")")
package=@PACKAGE@
base=$HOME/.local/opt
app=$base/$package
data_dir=${XDG_DATA_HOME:-"$HOME/.local/share"}
[[ $data_dir == /* ]] || data_dir=$HOME/.local/share
menu=$data_dir/applications/$package.desktop
marker=X-ChemRefine-Install=$package
[[ $# == 0 || ( $# == 1 && $1 == --uninstall ) ]] || fail "Usage: $0 [--uninstall]"
[[ $HOME == /* && $HOME != / && ! $HOME =~ [[:cntrl:]] ]] || fail 'Set HOME to your home directory.'

# Serialize upgrades and do not take ownership of unrelated files or links.
mkdir -p -- "$base" "${menu%/*}"
exec 9<"$base"
flock -n 9 || fail 'Another installation is in progress.'
if [[ -L $app || -e $app ]]; then
    [[ ! -L $app && -d $app && -f $app/.installed && ! -L $app/.installed ]] &&
        grep -Fqx "$marker" "$app/.installed" || fail "Unrecognized installation at $app"
fi
if [[ -L $menu || -e $menu ]]; then
    [[ ! -L $menu && -f $menu ]] && grep -Fqx "$marker" "$menu" ||
        fail "Refusing to replace the existing shortcut $menu"
fi

if [[ $# == 1 ]]; then
    rm -f -- "$menu"
    rm -rf -- "$app"
    printf 'Removed %s. Your projects and settings were kept.\n' "$package"
    exit
fi

[[ $base/ != "$source_dir/"* && $source_dir != "$app" ]] ||
    fail 'Run the installer from a newly extracted copy.'
work=$(mktemp -d "$base/.$package.XXXXXXXX")
shortcut=
cleanup() {
    if [[ -d $work/previous && ! -e $app ]]; then
        mv -T -- "$work/previous" "$app" || return 1
    fi
    rm -rf -- "$work"
    if [[ -n $shortcut ]]; then rm -f -- "$shortcut"; fi
}
trap cleanup EXIT
cp -a -- "$source_dir" "$work/new"
[[ ! -L $work/new/.installed && ! -e $work/new/.installed ]] || fail 'Use a fresh archive.'
printf '%s\n' "$marker" > "$work/new/.installed"
"$work/new/ChemRefine" --self-test 9<&-

# Desktop entry values are unescaped once before Exec argument quoting is decoded.
# Gio checks the executable before decoding %% in arguments. Use env as the
# fixed executable so a literal percent in a home directory is supported.
shortcut=$(mktemp "${menu%/*}/.$package.XXXXXXXX")
escaped=${app//\\/\\\\}
command_path=${escaped//\\/\\\\}
command_path=${command_path//%/%%}
command_path=${command_path//\"/\\\\\"}
command_path=${command_path//\$/\\\\\$}
command_path=${command_path//\`/\\\\\`}
{
    cat "$work/new/menu.ini"
    printf '%s\nExec=/usr/bin/env -- "%s/ChemRefine"\nIcon=%s/icon.png\n' "$marker" "$command_path" "$escaped"
} > "$shortcut"

# Failures while staging or testing leave the old copy in place.
if [[ -d $app ]]; then mv -T -- "$app" "$work/previous"; fi
mv -T -- "$work/new" "$app"
if ! mv -T -- "$shortcut" "$menu"; then
    mv -T -- "$app" "$work/new"
    fail 'Could not register the desktop shortcut.'
fi
printf 'Installed %s. Open ChemRefine from your applications menu.\n' "$app"
