#!/bin/zsh

set -euo pipefail

script_dir="${0:A:h}"
bundle="${1:-${script_dir:h}/.build/mac-translation/ShengjiTranslation.app}"
mkdir -p "${bundle}/Contents/MacOS"
cp "${script_dir}/TranslationHelper-Info.plist" "${bundle}/Contents/Info.plist"
/usr/bin/xcrun --sdk macosx swiftc -target "$(/usr/bin/uname -m)-apple-macosx15.0" -parse-as-library -O \
    -module-cache-path "${script_dir:h}/.build/mac-translation/ModuleCache" \
    "${script_dir}/TranslationHelper.swift" -o "${bundle}/Contents/MacOS/shengji-translate"
