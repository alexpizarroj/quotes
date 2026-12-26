#!/bin/sh
# Collect what the Lambda function runs into app/build. boto3 comes with Lambda.
set -e
cd "$(dirname "$0")"
rm -rf build
mkdir build
cp -R quotes_app build/
cp ../scripts/pick.py build/
rm -rf build/quotes_app/__pycache__
uv pip install --quiet --target build tzdata
