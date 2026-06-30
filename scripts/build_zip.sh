#!/bin/sh
set -eu
# boto3 is provided by the Lambda runtime; bundle only the extras.
# pyminizip ships only an sdist, so it is compiled from source here. This runs
# inside the python:3.12-slim build container (Linux x86_64), so the resulting
# extension matches the Lambda runtime architecture.
rm -rf dist
mkdir -p dist/pkg
uv pip install --target dist/pkg pg8000 pyminizip
cp handler.py default_query.sql dist/pkg/
python -c "import shutil; shutil.make_archive('dist/function', 'zip', 'dist/pkg')"
echo "built dist/function.zip"
