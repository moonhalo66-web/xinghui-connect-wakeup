"""Bootstrap in a project-local virtual environment. Uses only Python's standard library."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv

ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".venv"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(*args, test_base=None):
    label = "检查项目虚拟环境" if args[0] == "-c" else " ".join(map(str, args))
    print(">", label, flush=True)
    env = dict(os.environ, PYTHONNOUSERSITE="1", PYTHONUTF8="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    for var in ("PYTHONPATH", "PYTHONHOME", "PIP_TARGET", "PIP_PREFIX", "PIP_USER"):
        env.pop(var, None)
    if test_base:
        # Tests never need the operator's configuration, credentials or memory directory.
        for var in list(env):
            if var.upper().startswith(("XINGHUI_", "ONEBOT_", "SELF_MEMORY_", "DSH_", "BRAIN_",
                    "OPENAI_", "OLLAMA_", "QWEN_", "DASHSCOPE_", "ANTHROPIC_", "ANTIGRAVITY_",
                    "DEEPSEEK_", "HARNESS_", "NODE_OPTIONS", "NODE_PATH", "PYTHON_DOTENV_")):
                env.pop(var)
        env["NO_PROXY"] = "127.0.0.1,localhost,::1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["XINGHUI_BASE_DIR"] = str(test_base or ROOT)
    result = subprocess.run([str(PYTHON), *args], cwd=ROOT, env=env)
    if result.returncode:
        raise SystemExit(f"步骤失败，退出码 {result.returncode}。请根据上方提示处理后重试，已有配置会保留。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--social", action="store_true", help="安装浏览器扩展依赖，需自备 Edge")
    parser.add_argument("--harness", action="store_true", help="安装可选的官方 Harness SDK 和运行时")
    parser.add_argument("--configure", action="store_true", help="安装后在终端交互配置账号")
    parser.add_argument("--verify-only", action="store_true", help="仅使用已有环境进行离线验收")
    args = parser.parse_args()
    if not (3, 11) <= sys.version_info[:2] <= (3, 14):
        sys.exit("请使用 Python 3.11–3.14。Windows 可运行 py -3.13 install.py")
    if args.verify_only and (args.social or args.harness or args.configure):
        parser.error("--verify-only 不能和安装或配置选项同时使用")
    if not PYTHON.is_file():
        if args.verify_only:
            sys.exit("请先安装项目环境")
        if ENV.exists() and any(ENV.iterdir()):
            sys.exit("现有 .venv 不完整，请另选空目录安装。不会删除原有目录。")
        print("创建独立环境", ENV, flush=True)
        venv.create(ENV, with_pip=True)
    if not (ENV / "pyvenv.cfg").is_file():
        sys.exit(".venv 缺少 pyvenv.cfg，已停止")
    run("-c", "import sys,pathlib;sys.exit(0 if (3,11)<=sys.version_info[:2]<=(3,14) and "
        "pathlib.Path(sys.prefix).resolve()==pathlib.Path('.venv').resolve() else '虚拟环境无效或 Python 版本不支持')")
    if not args.verify_only:
        deps = ["-r", "requirements-social.txt" if args.social else "requirements.txt"]
        if args.harness:
            deps += ["-r", "requirements-harness.txt"]
        run("-m", "pip", "install", *deps)
        run("setup_local.py", "init")
    run("-m", "pip", "check")
    print("正在用临时账号和本机模拟服务测试，约需一分钟。可选组件未安装时会跳过对应测试。", flush=True)
    with TemporaryDirectory(prefix="xinghui-check-") as tmp:
        run("-m", "unittest", "discover", "-s", "tests", "-b", test_base=tmp)
        run("scripts/regression_check.py", test_base=tmp)
    run("scripts/privacy_audit.py")
    print("离线验收完成，未登录平台或发送真实消息。", flush=True)
    if args.configure:
        run("setup_local.py", "configure")
        run("setup_local.py", "check")
    if not args.verify_only:
        print("虚拟环境解释器", PYTHON)
        if not args.configure:
            print("首次使用可运行", PYTHON, "setup_local.py configure")
        print("下一步请按 docs/platforms.md 登录并设置 OneBot，然后用项目解释器运行 setup_local.py doctor。")
        print("准备好后双击 start.cmd 或用项目解释器启动 xinghui_qq_bot.py。")


if __name__ == "__main__":
    main()
