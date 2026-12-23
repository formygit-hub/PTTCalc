@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === [1/2] 安装依赖（含 PyInstaller）===
python -m pip install -r requirements.txt
python -m pip install pyinstaller
if errorlevel 1 goto :err

echo === [2/2] 打包 Windows 可执行文件 ===
python -m PyInstaller --noconfirm --clean PTTCalc.spec
if errorlevel 1 goto :err

echo === [3/3] 内置模型随包复制到 exe 旁 models 目录 ===
if exist models (
    xcopy /E /I /Y /Q models "dist\PTTCalc\models" >nul
)

echo.
echo 打包完成： dist\PTTCalc\PTTCalc.exe
echo 模型已内置在 exe 旁的 models\ 目录；如需更换，替换该目录或在托盘「设置 - 模型」里下载/选择。
pause
exit /b 0

:err
echo.
echo 打包失败，请把上方报错信息反馈排查。
pause
exit /b 1
