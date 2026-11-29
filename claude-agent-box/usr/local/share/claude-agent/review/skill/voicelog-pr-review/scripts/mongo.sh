#!/usr/bin/env bash
# mongo.sh '<js>' [db] — run mongosh INSIDE the mongo container (a host mongod on 27017 would
# otherwise shadow it). Default db: the individual tenant, vylo_tenant_te000.
# Tip: db.setProfilingLevel(2) before a request and db.system.profile.find({ns: "<db>.<coll>"})
# after it shows exactly which reads and writes that request made. Set it back to 0 when done.
docker exec -i vylo-dev-mongo-1 mongosh --quiet "${2:-vylo_tenant_te000}" --eval "${1:?js}" </dev/null
