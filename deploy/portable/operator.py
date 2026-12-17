"""Invoke the reviewed checkout's operator with isolated Python and a fixed import path."""
from pathlib import Path
import runpy
import sys

source = Path(__file__).resolve().parents[2]/'portable'
sys.path.insert(0,str(source))
runpy.run_path(str(source/'teleagent'),run_name='__main__')
