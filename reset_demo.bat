@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ستحذف هذه العملية مجلد data بالكامل: قاعدة البيانات التجريبية،
echo مفتاح الفلفل card_pepper.key، وملفات أسرار البطاقات المصدّرة.
echo لا يمكن التراجع عن ذلك.
choice /C YN /M "هل تريد المتابعة"
if errorlevel 2 goto :cancel
if exist data rmdir /s /q data
if exist data goto :failed
echo تم الحذف. شغّل run.bat لإنشاء قاعدة بيانات جديدة نظيفة.
goto :end
:cancel
echo تم الإلغاء — لم يُحذف شيء.
goto :end
:failed
echo تعذر حذف بعض الملفات — أغلق التطبيق والمتصفح ثم أعد المحاولة.
:end
pause
