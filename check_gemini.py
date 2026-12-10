"""Quick live check of the Gemini fallback. Usage:
    GEMINI_API_KEY=xxx python check_gemini.py
"""
import json, logging, os, sys
logging.basicConfig(level=logging.WARNING)
from app import llm_fallback
from app.compiler import compile_rule_text

if not llm_fallback.enabled():
    sys.exit("GEMINI_API_KEY is not set")
rule = ("If the amount exceeds fifty thousand taka then hold it as an account takeover, "
        "and keep checking the rest.")
out = compile_rule_text(rule)
print(json.dumps(out["when"]))
ok = out["when"] == {"fact": "event.amount", "op": "gt", "value": 50000}
print("FALLBACK OK" if ok else "FALLBACK GAVE SOMETHING ELSE (see above)")
