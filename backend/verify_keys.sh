#!/bin/sh
TOKEN="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJkMmFjZTc0ZC05NDg1LTQ4ZjAtOTRmMy1hNWI4YTI1NDY4NTIiLCJ0aWQiOiIyODhkOWQzMC1hZmZiLTQ4ZTktOTc2My0zNDhmZTgzZDQwYmIiLCJ0eXBlIjoiYWNjZXNzIiwiaWF0IjoxNzg1MTUxODEzLCJleHAiOjE3ODUxNTM2MTMsImp0aSI6ImZlNTNlNzM5YTdiMDQ4YWFhYjVlMzhjY2U3YWRmYzUyIiwicm9sZSI6InN1cGVyX2FkbWluIn0.PX1fk_yeDLkDg6EJGaHZXWFs-WH5YCf3Iql4CCyH2ZI"
echo "=== GET /api/keys ==="
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/keys
echo ""
echo "=== GET /api/v1/traders (list) ==="
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/traders
echo ""
