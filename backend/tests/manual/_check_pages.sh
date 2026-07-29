#!/bin/sh
echo "=== forgot-password ==="
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:3000/forgot-password
echo "=== reset-password ==="
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:3000/reset-password
echo "=== verify-email ==="
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:3000/verify-email
echo "=== login/totp ==="
curl -s -o /dev/null -w "HTTP %{http_code}\n" "http://localhost:3000/login/totp?challenge=test&email=test&expires=300"
echo "=== login ==="
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:3000/login
echo "=== account ==="
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:3000/account
