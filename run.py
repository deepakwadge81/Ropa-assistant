"""Entry point for PyInstaller and for running from source:  python run.py"""
import sys

from ropa_tool.app import main

if __name__ == "__main__":
    sys.exit(main())
