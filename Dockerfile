FROM gcc:14-bookworm AS engine
WORKDIR /src
COPY arena/greedy_engine.cpp .
RUN g++ -std=c++20 -O3 -static -o /greedy_engine greedy_engine.cpp

FROM python:3.11-slim
RUN pip install --no-cache-dir gunicorn==23.0.0 \
    && groupadd -g 10001 arena \
    && useradd -u 10001 -g arena --no-create-home arena \
    && install -d -o arena -g arena /data
WORKDIR /app
COPY arena/ arena/
COPY static/ static/
COPY --from=engine /greedy_engine /app/build/greedy_engine
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    ARENA_WORD_LIST=/data/csw24.txt ARENA_DB=/data/arena.db ARENA_AUDIT_DIR=/audit
USER arena
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3).close()"
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "120", "arena.wsgi:app"]
