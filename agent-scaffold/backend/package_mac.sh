#!/usr/bin/env bash
# 在 macOS 上把桌面端打包成可分发 .app / .dmg
# 前置：brew install create-dmg   （用于生成可拖拽安装的 .dmg）
set -e
cd "$(dirname "$0")"

APP_NAME="Mini Agent Workbench"
DMG_NAME="MiniAgentWorkbench.dmg"   # 无空格，便于 CI 上传 / 命令行操作
PYTHON=${PYTHON:-python3}

echo "==> 1) 创建 venv 并安装依赖"
"$PYTHON" -m venv .venv-mac
# shellcheck disable=SC1091
. .venv-mac/bin/activate
pip install --upgrade pip
pip install -r requirements-macos.txt

echo "==> 2) py2app 构建 .app"
rm -rf build dist
"$PYTHON" setup_mac.py py2app

APP_PATH="dist/$APP_NAME.app"
if [ ! -d "$APP_PATH" ]; then
  echo "构建失败：未生成 $APP_PATH"
  exit 1
fi

echo "==> 3) 本机可运行的 .app 已生成：$APP_PATH"
echo "    未签名版本本机可直接跑；首次若被拦截："
echo "      xattr -dr com.apple.quarantine \"$APP_PATH\""
echo "    或在『系统设置 → 隐私与安全性』里点『仍要打开』。"

# 4) 打包成 .dmg（需 brew install create-dmg）
if command -v create-dmg >/dev/null 2>&1; then
  echo "==> 4) 生成 .dmg（含 Applications 快捷方式，可拖拽安装）"
  DMG_DIR=dist_dmg
  rm -rf "$DMG_DIR" && mkdir -p "$DMG_DIR"
  cp -R "$APP_PATH" "$DMG_DIR/"
  ln -s /Applications "$DMG_DIR/Applications" 2>/dev/null || true
  # 若已存在同名 dmg 先删，避免 create-dmg 报“文件已存在”
  rm -f "dist/$DMG_NAME"
  create-dmg "dist/$DMG_NAME" "$DMG_DIR" || echo "create-dmg 失败，可手动用 Disk Utility 制作"
  echo "==> 完成：dist/$DMG_NAME"
else
  echo "==> 跳过 .dmg（未安装 create-dmg）。安装方式："
  echo "      brew install create-dmg 后重跑本脚本，"
  echo "      或手动把 $APP_PATH 拖到 /Applications。"
fi

echo ""
echo "==> 分发给他人（他机双击不报『无法验证开发者』）需要 Apple 开发者签名 + 公证："
echo "    codesign --deep --force --options runtime -s 'Developer ID Application: <你的证书>' \"$APP_PATH\""
echo "    xcrun notarytool submit \"dist/$DMG_NAME\" --keychain-profile '<profile>' --wait"
echo "    xcrun stapler staple \"dist/$DMG_NAME\""
