#!/bin/zsh

set -euo pipefail

script_dir="${0:A:h}"
project_root="${script_dir:h}"
app_bundle="${1:-${project_root}/dist/声迹.app}"
install_target=""
if [[ "${1:-}" == "--install" ]]; then
    install_target="/Applications/Shengji.app"
    app_bundle="${project_root}/.build/mac-install/Shengji.app"
fi
contents_dir="${app_bundle}/Contents"

mkdir -p "${contents_dir}/MacOS" "${contents_dir}/Resources/zh-Hans.lproj"
cp "${script_dir}/Info.plist" "${contents_dir}/Info.plist"
cp "${script_dir}/zh-Hans.lproj/InfoPlist.strings" "${contents_dir}/Resources/zh-Hans.lproj/InfoPlist.strings"
cp "${script_dir}/local-transcriber-launcher" "${contents_dir}/MacOS/local-transcriber-launcher"
cp "${script_dir}/assets/AppIcon.icns" "${contents_dir}/Resources/AppIcon.icns"
chmod +x "${contents_dir}/MacOS/local-transcriber-launcher"
ln -sfn "${project_root}" "${contents_dir}/Resources/project"
autoload -Uz is-at-least
if sdk_version=$(/usr/bin/xcrun --sdk macosx --show-sdk-version 2>/dev/null) && is-at-least 15.0 "${sdk_version}"; then
    /bin/zsh "${script_dir}/build_translation_helper.sh" "${contents_dir}/Resources/ShengjiTranslation.app"
else
    echo "未找到 macOS 15 或更新的 SDK，跳过系统翻译组件。"
fi
/usr/bin/touch "${app_bundle}"

echo "已生成：${app_bundle}"

if [[ -n "${install_target}" ]]; then
    if [[ -L "${install_target}" ]] || {
        [[ -e "${install_target}" ]] &&
            [[ "$(/usr/bin/plutil -extract CFBundleIdentifier raw "${install_target}/Contents/Info.plist" 2>/dev/null)" != "com.localtranscriber.desktop" ]]
    }; then
        print -u2 "安装位置已有其他项目，未覆盖：${install_target}"
        exit 1
    fi
    /usr/bin/ditto "${app_bundle}" "${install_target}"
    echo "已安装：${install_target}"
fi
