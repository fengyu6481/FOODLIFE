"""Read a key from stdin and send it over SSH without command-line exposure."""
import subprocess
import sys

key = sys.stdin.readline().strip()
if not key.startswith("sk-") or any(c.isspace() for c in key):
    raise SystemExit("Invalid API key format")
config = ("DEEPSEEK_API_KEY=" + key + "\n"
          "DEEPSEEK_BASE_URL=https://api.deepseek.com\n"
          "DEEPSEEK_MODEL=deepseek-chat\n")
result = subprocess.run(
    ["ssh", "-o", "BatchMode=yes", "aliyun",
     "umask 077; cat > /etc/food-agent.env && chmod 600 /etc/food-agent.env && systemctl restart food-agent"],
    input=config.encode("utf-8"), capture_output=True,
)
if result.returncode:
    raise SystemExit("Server configuration failed")
print("DeepSeek configuration saved; service restarted.")
