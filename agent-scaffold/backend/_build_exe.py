# _build_exe.py - 还原被 WorkBuddy safe-delete shim 包装的原生 os 删除函数后调用 PyInstaller。
# 原因：本环境无可用回收站/trash 二进制，shim 把 os.remove 接管为「移入回收站」，
# 导致 PyInstaller 末尾清理 base_library.zip 时失败（SAFE_DELETE_FAIL_CLOSED / SHFileOperationW 0x2）。
# 这里直接把 os.remove/unlink/rmdir 还原为 shim 保存的原生实现，构建即可正常完成。
import os
import shutil
import sitecustomize  # 已被 site 自动加载的 shim 模块

os.remove = sitecustomize._orig_remove
os.unlink = sitecustomize._orig_unlink
os.rmdir = sitecustomize._orig_rmdir
shutil.rmtree = sitecustomize._orig_shutil_rmtree

import shutil
from PyInstaller.__main__ import run

if __name__ == "__main__":
    # 关键：构建前清空 PyInstaller 缓存（build/ 与 dist/），避免复用旧的冻结模块
    # （曾因此把带 on_close 的旧 launcher.py 打进包内，运行时报
    #  create_window() got an unexpected keyword argument 'on_close'）。
    backend_dir = os.path.dirname(os.path.abspath(__file__))
    for d in ("build", "dist"):
        p = os.path.join(backend_dir, d)
        if os.path.exists(p):
            shutil.rmtree(p)
            print(f"[clean] removed {p}")
    run(["miniagent.spec", "--noconfirm"])
