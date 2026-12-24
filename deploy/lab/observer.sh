#!/bin/bash
# Works either sourced or executed by the official entrypoint.
case "$DBPILOT_MYSQL_PASSWORD" in
  *[!a-fA-F0-9]*|'') echo "A hex-only lab password is required" >&2; exit 2 ;;
esac
MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=socket -uroot <<SQL
CREATE USER 'dbpilot'@'%' IDENTIFIED BY '$DBPILOT_MYSQL_PASSWORD';
GRANT SELECT ON performance_schema.global_status TO 'dbpilot'@'%';
GRANT SELECT ON performance_schema.data_lock_waits TO 'dbpilot'@'%';
SQL
