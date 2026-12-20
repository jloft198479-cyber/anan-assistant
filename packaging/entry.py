import sys

from digital_human.main import main

if __name__ == "__main__":
    # 双击 exe 不带参数：直接进桌宠。命令行显式给了参数就照给的来
    # （例如 --lesson 打开网页版、--setup-key 重新填 Key）。
    raise SystemExit(main(sys.argv[1:] or ["--pet"]))
