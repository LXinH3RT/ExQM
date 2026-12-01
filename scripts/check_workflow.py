"""检查 workflow 里每个 bash 步骤的语法，避免再次「前面的检查都过了、
最后一行把整步带崩」。

这类问题很值得单独写个检查：CI 的失败信息只有一句
`Process completed with exit code 2`，而真正的原因藏在几十行脚本中间，
上次就是 `grep -oP` 在 macOS 的 BSD grep 上不支持导致的。
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

WF = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"
BASH = r"C:\Program Files\Git\bin\bash.exe"


def main() -> int:
    data = yaml.safe_load(WF.read_text(encoding="utf-8"))
    problems = []
    for job_name, job in (data.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            script = step.get("run")
            if not script:
                continue
            name = step.get("name") or "?"
            shell = step.get("shell")
            # 只检查显式声明 bash 的；pwsh / cmd 的归属其它语法
            if shell not in ("bash", "sh"):
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False,
                                             encoding="utf-8", newline="\n") as f:
                f.write(script)
                path = f.name
            r = subprocess.run([BASH, "-n", path], capture_output=True, text=True)
            if r.returncode != 0:
                problems.append(f"{job_name}/{name}:\n{r.stderr.strip()}")
            else:
                print(f"OK   {job_name}/{name}")
            Path(path).unlink(missing_ok=True)

    if problems:
        print("\n语法错误：")
        for p in problems:
            print(p)
        return 1
    print("\n全部 bash 步骤语法正确")
    return 0


if __name__ == "__main__":
    sys.exit(main())
