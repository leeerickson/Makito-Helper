"""Writes version_info.txt for PyInstaller, so Windows shows the version,
product name and description in the exe's Properties > Details tab."""
from version import __version__

parts = [int(x) for x in __version__.split(".")] + [0] * 4
v = tuple(parts[:4])
text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'SI Makito Helper - enable/disable Makito HTTP over SSH'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', 'MakitoHelper'),
      StringStruct('OriginalFilename', 'MakitoHelper.exe'),
      StringStruct('ProductName', 'SI Makito Helper'),
      StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
with open("version_info.txt", "w", encoding="utf-8") as f:
    f.write(text)
print("version_info.txt for", __version__)
