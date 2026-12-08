@echo off
REM Builds dist\MakitoHelper.exe (run on Windows with Python 3.10+ installed)
python -m pip install -r requirements.txt -r requirements-build.txt || exit /b 1
python make_version_file.py || exit /b 1
python -m PyInstaller --noconfirm --onefile --windowed --collect-data customtkinter --add-data "assets;assets" --hidden-import keyring.backends.Windows --version-file version_info.txt --icon assets/app_icon.ico --splash assets/splash_boot.png --name MakitoHelper makito_helper.py || exit /b 1
echo.
echo Built dist\MakitoHelper.exe
