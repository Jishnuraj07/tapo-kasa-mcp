import os
import tempfile

# Keep tests away from the real ~/.tapo-kasa-mcp (the server module loads it on import).
os.environ["TAPO_KASA_MCP_HOME"] = tempfile.mkdtemp(prefix="tapo-kasa-mcp-test-")
