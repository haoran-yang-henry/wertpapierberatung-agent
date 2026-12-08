"""python -m advisory_agent.graph.export [Zieldatei] – kompilierten Graphen als Mermaid ausgeben."""

import sys

from advisory_agent.graph.build import mermaid

if __name__ == "__main__":
    text = mermaid()
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
