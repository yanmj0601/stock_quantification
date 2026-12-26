#!/bin/sh
# 从本机通过 SSH 调用。数据库和 pytest 只共享一个无外部接口的网络命名空间。
set -eu
run=$1
image=$2
archive=$3
db="evoquant-test-db-$run"
runner="evoquant-test-py-$run"
cleanup() {
    docker rm -f "$runner" "$db" >/dev/null 2>&1 || true
    if docker inspect "$db" >/dev/null 2>&1 || docker inspect "$runner" >/dev/null 2>&1; then
        echo '临时容器未能清理' >&2
        exit 1
    fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

export POSTGRES_PASSWORD="$(cat /proc/sys/kernel/random/uuid)"
export PGPASSWORD="$(cat /proc/sys/kernel/random/uuid)"
docker run -d --rm --pull never --name "$db" --network none --cpus 1 --memory 1g \
    --tmpfs /var/lib/postgresql:rw,nosuid,nodev,size=512m \
    -e POSTGRES_PASSWORD -e POSTGRES_DB=evoquant_test postgres:18-alpine \
    -c listen_addresses=127.0.0.1 >/dev/null
unset POSTGRES_PASSWORD

# 初始化阶段 postgres 只监听 Unix 套接字，等待正式进程开放回环地址。
i=0
until docker exec "$db" pg_isready -q -h 127.0.0.1 -U postgres -d evoquant_test; do
    i=$((i+1))
    if [ "$i" -ge 60 ]; then echo '临时数据库未就绪' >&2; exit 1; fi
    sleep 1
done
printf "CREATE ROLE stock_quantification_test LOGIN PASSWORD '%s';\nGRANT CREATE ON DATABASE evoquant_test TO stock_quantification_test;\n" "$PGPASSWORD" |
    docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U postgres -d evoquant_test

export EVOQUANT_TEST_DB_URL=postgresql://stock_quantification_test@127.0.0.1/evoquant_test
export EVOQUANT_DB_URL=$EVOQUANT_TEST_DB_URL
docker run --rm -i --pull never --name "$runner" --network "container:$db" \
    --cpus 2 --memory 2g --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /work:mode=1777,size=128m --tmpfs /tmp:mode=1777,size=256m \
    -e PGPASSWORD -e EVOQUANT_TEST_DB_URL -e EVOQUANT_DB_URL \
    "$image" sh -ec '
        tar -xzf -
        python -m pytest -q --tb=short --disable-warnings -rs --junitxml=/tmp/results.xml
        python -c "from xml.etree import ElementTree as ET
if ET.parse(\"/tmp/results.xml\").find(\".//skipped\") is not None:
    raise SystemExit(\"NAS 全量测试存在跳过项\")"
    ' < "$archive"
