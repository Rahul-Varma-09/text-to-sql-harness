#!/bin/bash
# Runs the Homebrew ClickHouse as a login agent for the integration stack: HTTP on
# T2S_CH_HTTP_PORT (127.0.0.1 only), the admin user from compose.env, data under
# $(brew --prefix)/var/lib/clickhouse, and small diagnostic logs (clickhouse_system_logs.xml).
# The server runs in UTC whatever the machine's zone. Safe to run again; data is kept. The
# read-only users and row policies come from `make infra-seed`.
set -euo pipefail
cd "$(dirname "$0")/../../.."
set -a; . tests/infra/compose.env; set +a
PREFIX=$(brew --prefix)
ETC=$PREFIX/etc/clickhouse-server; DATA=$PREFIX/var/lib/clickhouse; LOG=$PREFIX/var/log/clickhouse-server
LABEL=com.t2s.clickhouse; PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
mkdir -p "$ETC/config.d" "$DATA" "$LOG"
cp tests/infra/native/clickhouse_system_logs.xml "$ETC/config.d/system_logs.xml"
cat > "$ETC/config.xml" <<XML
<clickhouse>
    <logger><level>warning</level><log>$LOG/clickhouse-server.log</log><errorlog>$LOG/clickhouse-server.err.log</errorlog><size>100M</size><count>3</count></logger>
    <!-- UTC, as the containers ran: dates the pipeline sends in UTC are read in the server's
         zone, and a local zone shifts date ranges and buckets at day boundaries -->
    <timezone>UTC</timezone>
    <listen_host>127.0.0.1</listen_host>
    <http_port>$T2S_CH_HTTP_PORT</http_port>
    <tcp_port>59000</tcp_port>
    <interserver_http_port>59009</interserver_http_port>
    <mysql_port remove="1"/>
    <postgresql_port remove="1"/>
    <path>$DATA/</path>
    <tmp_path>$DATA/tmp/</tmp_path>
    <user_files_path>$DATA/user_files/</user_files_path>
    <format_schema_path>$DATA/format_schemas/</format_schema_path>
    <user_directories>
        <users_xml><path>users.xml</path></users_xml>
        <local_directory><path>$DATA/access/</path></local_directory>
    </user_directories>
    <query_log><database>system</database><table>query_log</table><flush_interval_milliseconds>7500</flush_interval_milliseconds></query_log>
    <mark_cache_size>268435456</mark_cache_size>
    <max_server_memory_usage_to_ram_ratio>0.5</max_server_memory_usage_to_ram_ratio>
</clickhouse>
XML
HASH=$(printf %s "$T2S_CH_ADMIN_PASSWORD" | shasum -a 256 | cut -d' ' -f1)
umask 077
cat > "$ETC/users.xml" <<XML
<clickhouse>
    <profiles><default/><readonly><readonly>1</readonly></readonly></profiles>
    <users>
        <$T2S_CH_ADMIN_USER>
            <password_sha256_hex>$HASH</password_sha256_hex>
            <networks><ip>::1</ip><ip>127.0.0.1</ip></networks>
            <profile>default</profile><quota>default</quota>
            <access_management>1</access_management>
            <named_collection_control>1</named_collection_control>
        </$T2S_CH_ADMIN_USER>
    </users>
    <quotas><default><interval><duration>3600</duration><queries>0</queries><errors>0</errors><result_rows>0</result_rows><read_rows>0</read_rows><execution_time>0</execution_time></interval></default></quotas>
</clickhouse>
XML
umask 022
cat > "$PLIST" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PREFIX/bin/clickhouse</string><string>server</string><string>--config-file=$ETC/config.xml</string></array>
  <key>WorkingDirectory</key><string>$DATA</string>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>SoftResourceLimits</key><dict><key>NumberOfFiles</key><integer>262144</integer></dict>
  <key>StandardErrorPath</key><string>$LOG/launchd.err.log</string>
</dict></plist>
XML
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
for _ in $(seq 1 30); do launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break; sleep 1; done
launchctl bootstrap "gui/$(id -u)" "$PLIST"
for _ in $(seq 1 60); do curl -sf "127.0.0.1:$T2S_CH_HTTP_PORT/ping" >/dev/null && { echo "ClickHouse is up on $T2S_CH_HTTP_PORT"; exit 0; }; sleep 1; done
echo "ClickHouse did not answer; see $LOG" >&2; exit 1
