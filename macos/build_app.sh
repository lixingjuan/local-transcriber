#!/bin/zsh

set -euo pipefail

script_dir="${0:A:h}"
project_root="${script_dir:h}"
app_bundle="${project_root}/dist/声迹.app"
contents_dir="${app_bundle}/Contents"

mkdir -p "${contents_dir}/MacOS" "${contents_dir}/Resources"
cp "${script_dir}/Info.plist" "${contents_dir}/Info.plist"
cp "${script_dir}/local-transcriber-launcher" "${contents_dir}/MacOS/local-transcriber-launcher"
cp "${script_dir}/assets/AppIcon.icns" "${contents_dir}/Resources/AppIcon.icns"
chmod +x "${contents_dir}/MacOS/local-transcriber-launcher"
ln -sfn "${project_root}" "${contents_dir}/Resources/project"
/usr/bin/touch "${app_bundle}"

echo "已生成：${app_bundle}"
