@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo تشغيل الاختبارات الكاملة (91 اختباراً)...
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m unittest discover -s tests -v
) else (
  python -m unittest discover -s tests -v
)
echo.
echo للاختبارات الموسعة: python bench\test_cards_e2e.py ثم python bench\test_store_scale.py
pause
