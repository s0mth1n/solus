"""`python -m solus` still starts the agent: it is `python -m stick`."""
import runpy

runpy.run_module("stick", run_name="__main__", alter_sys=True)
