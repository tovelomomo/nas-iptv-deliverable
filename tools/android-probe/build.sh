#!/bin/bash
set -euo pipefail
cd /work
mkdir -p build/classes build/dex
SDK=/opt/android
TOOLS="$SDK/build-tools/36.0.0"
javac -source 8 -target 8 -classpath "$SDK/platforms/android-30/android.jar:libs/*" -d build/classes $(find src -name '*.java')
jar cf build/classes.jar -C build/classes .
"$TOOLS/d8" --lib "$SDK/platforms/android-30/android.jar" --min-api 21 --output build/dex build/classes.jar libs/*.jar
"$TOOLS/aapt" package -f -M AndroidManifest.xml -I "$SDK/platforms/android-30/android.jar" -F build/unsigned.apk
cd build/dex
jar uf ../unsigned.apk classes.dex
cd ../..
if [ ! -f build/debug.keystore ]; then keytool -genkeypair -keystore build/debug.keystore -storepass android -keypass android -alias probe -dname CN=NASProbe -keyalg RSA -validity 3650; fi
"$TOOLS/apksigner" sign --ks build/debug.keystore --ks-pass pass:android --out build/probe.apk build/unsigned.apk
