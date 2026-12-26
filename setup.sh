#!/bin/bash
# So Clover Online — Quick Setup Script
set -euo pipefail

echo "🍀 Setting up So Clover Online..."

# Create virtual environment if it doesn't exist
if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    if python3 -m venv venv 2>/dev/null; then
        :
    else
        python3 -m venv --without-pip venv
        curl -fsSL https://bootstrap.pypa.io/get-pip.py | ./venv/bin/python
    fi
fi

# Install dependencies
./venv/bin/pip install -r requirements.txt --quiet

# Validate environment
if [ -z "${DJANGO_SECRET_KEY:-}" ]; then
    echo "WARNING: DJANGO_SECRET_KEY not set. Using insecure default for development."
fi

# Database setup (migrations only - never run makemigrations in setup)
./venv/bin/python manage.py migrate --no-input

# Collect static files
./venv/bin/python manage.py collectstatic --no-input

# Verify setup
echo "Running tests..."
./venv/bin/python manage.py test --verbosity=2

echo ""
echo "✅ Setup complete!"
echo ""
echo "▶  Start the server:"
echo "   ./venv/bin/python manage.py runserver"
echo ""
echo "   Then open: http://localhost:8000"
