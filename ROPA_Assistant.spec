# PyInstaller spec – builds "dist/ROPA Assistant/ROPA Assistant.exe" (one folder, no console).
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["run.py"],
    pathex=["."],
    datas=[("ropa_tool/resources", "resources")],
    hiddenimports=collect_submodules("ropa_tool") + ["extract_msg", "striprtf.striprtf"],
    excludes=["tkinter", "matplotlib", "numpy.tests", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtPdf",
              "PySide6.QtCharts", "PySide6.QtDataVisualization", "pytest", "ropa_tool.tests",
              "onnxruntime", "networkx", "sympy", "pymupdf4llm", "pymupdf_layout", "tabulate", "yaml", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ROPA Assistant", console=False,
          icon="ropa_tool/resources/app.ico", version=None, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="ROPA Assistant", upx=False)
