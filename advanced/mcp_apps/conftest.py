import sys
from pathlib import Path

# Make `import case_review` work for tests under advanced/mcp_apps/tests/.
sys.path.insert(0, str(Path(__file__).parent))
