"""Show Ollama's model-download progress (JSON lines from /api/pull on stdin). Exit 1 if the pull failed."""
import json
import sys


def main(stream=sys.stdin, out=sys.stdout):
    last, success = "", False
    for line in stream:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("error"):
            print("\n  " + str(m["error"]), file=out)
            return 1
        status = str(m.get("status", ""))
        success = success or status == "success"
        if m.get("total"):
            status += f"  {100 * m.get('completed', 0) / m['total']:5.1f}%"
        if status != last:
            print("\r  " + status.ljust(60), end="", flush=True, file=out)
            last = status
    print(file=out)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
