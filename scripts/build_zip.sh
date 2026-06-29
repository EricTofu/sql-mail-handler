#!/bin/sh
set -eu
# boto3 is provided by the Lambda runtime; bundle only the extras.
rm -rf dist
mkdir -p dist/pkg
uv pip install --target dist/pkg pg8000 pyzipper
cp handler.py default_query.sql dist/pkg/
python -c "import shutil; shutil.make_archive('dist/function', 'zip', 'dist/pkg')"
echo "built dist/function.zip"
