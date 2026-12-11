"""Ajusta o projeto Android gerado pelo Capacitor (roda no GitHub, depois do `npx cap add android`)."""
import os
import re

man = "android/app/src/main/AndroidManifest.xml"
s = open(man, encoding="utf-8").read()
# tela sempre em pé e teclado sem empurrar o layout
if "screenOrientation" not in s:
    s = s.replace('android:name=".MainActivity"',
                  'android:name=".MainActivity"\n            android:screenOrientation="portrait"\n            android:windowSoftInputMode="adjustPan"', 1)
# vibração no bipe
if "android.permission.VIBRATE" not in s:
    s = s.replace('<uses-permission android:name="android.permission.INTERNET" />',
                  '<uses-permission android:name="android.permission.INTERNET" />\n    <uses-permission android:name="android.permission.VIBRATE" />', 1)
open(man, "w", encoding="utf-8").write(s)

# versão = número da rodada no GitHub (o coletor aceita atualizar por cima)
build = "android/app/build.gradle"
g = open(build, encoding="utf-8").read()
n = os.environ.get("GITHUB_RUN_NUMBER", "1")
g = re.sub(r"versionCode \d+", f"versionCode {n}", g)
g = re.sub(r'versionName "[^"]*"', f'versionName "1.0.{n}"', g)
open(build, "w", encoding="utf-8").write(g)
print(f"Android ajustado: retrato, vibração, versão 1.0.{n}")
