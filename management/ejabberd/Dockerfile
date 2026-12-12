FROM ejabberd/ecs:latest@sha256:8ebff5b218e686d5dbd93850ea17556d5b70d4c15918c3613e9302a357798e0e AS ejabberd_headers

FROM erlang:27-alpine@sha256:50a8fb19a91f815e540744130a186420cf98f6b9d0f1fe30530c99cadd9031cd AS builder
COPY --from=ejabberd_headers /home/ejabberd/lib /ejabberd_lib

RUN mkdir -p /tmp/src && printf '%s\n' \
  '-module(mod_prometheus).' \
  '-behaviour(gen_mod).' \
  '-export([start/2, stop/1, depends/2, mod_options/1, process/2, on_send/1, on_recv/1]).' \
  '-include("ejabberd_http.hrl").' \
  'start(Host, _Opts) ->' \
  '    ensure_counters(),' \
  '    ejabberd_hooks:add(user_send_packet, Host, ?MODULE, on_send, 50),' \
  '    ejabberd_hooks:add(user_receive_packet, Host, ?MODULE, on_recv, 50),' \
  '    ok.' \
  'stop(Host) ->' \
  '    ejabberd_hooks:delete(user_send_packet, Host, ?MODULE, on_send, 50),' \
  '    ejabberd_hooks:delete(user_receive_packet, Host, ?MODULE, on_recv, 50),' \
  '    ok.' \
  'depends(_Host, _Opts) -> [].' \
  'mod_options(_Host) -> [].' \
  'ensure_counters() ->' \
  '    case persistent_term:get(ejabberd_prom_counters, undefined) of' \
  '        undefined ->' \
  '            Ref = counters:new(4, [write_concurrency]),' \
  '            persistent_term:put(ejabberd_prom_counters, Ref),' \
  '            Ref;' \
  '        Ref -> Ref' \
  '    end.' \
  'on_send({Pkt, _C2SState} = Acc) when element(1, Pkt) =:= message ->' \
  '    Ref = ensure_counters(),' \
  '    counters:add(Ref, 1, 1),' \
  '    counters:add(Ref, 3, 1),' \
  '    Acc;' \
  'on_send(Acc) ->' \
  '    Ref = ensure_counters(),' \
  '    counters:add(Ref, 3, 1),' \
  '    Acc.' \
  'on_recv({Pkt, _C2SState} = Acc) when element(1, Pkt) =:= message ->' \
  '    Ref = ensure_counters(),' \
  '    counters:add(Ref, 2, 1),' \
  '    counters:add(Ref, 4, 1),' \
  '    Acc;' \
  'on_recv(Acc) ->' \
  '    Ref = ensure_counters(),' \
  '    counters:add(Ref, 4, 1),' \
  '    Acc.' \
  'process(_Path, #request{method = '\''GET'\''}) ->' \
  '    Ref = ensure_counters(),' \
  '    MsgSent = counters:get(Ref, 1),' \
  '    MsgRecv = counters:get(Ref, 2),' \
  '    StzSent = counters:get(Ref, 3),' \
  '    StzRecv = counters:get(Ref, 4),' \
  '    Mem = erlang:memory(total),' \
  '    Procs = erlang:system_info(process_count),' \
  '    Sessions = ejabberd_sm:connected_users_number(),' \
  '    RegUsers = ejabberd_auth:count_users(<<"macon.local">>), ' \
  '    Body = io_lib:format(' \
  '        "# HELP erlang_vm_memory_bytes_total Total memory allocated by the Erlang VM in bytes.\n"' \
  '        "# TYPE erlang_vm_memory_bytes_total gauge\n"' \
  '        "erlang_vm_memory_bytes_total ~B\n"' \
  '        "# HELP erlang_vm_process_count Number of active Erlang processes on the node.\n"' \
  '        "# TYPE erlang_vm_process_count gauge\n"' \
  '        "erlang_vm_process_count ~B\n"' \
  '        "# HELP ejabberd_connected_users Number of currently connected XMPP user sessions.\n"' \
  '        "# TYPE ejabberd_connected_users gauge\n"' \
  '        "ejabberd_connected_users ~B\n"' \
  '        "# HELP ejabberd_registered_users Total number of registered XMPP accounts on macon.local.\n"' \
  '        "# TYPE ejabberd_registered_users gauge\n"' \
  '        "ejabberd_registered_users ~B\n"' \
  '        "# HELP ejabberd_messages_sent_total Total number of XMPP message stanzas sent by clients.\n"' \
  '        "# TYPE ejabberd_messages_sent_total counter\n"' \
  '        "ejabberd_messages_sent_total ~B\n"' \
  '        "# HELP ejabberd_messages_received_total Total number of XMPP message stanzas delivered to clients.\n"' \
  '        "# TYPE ejabberd_messages_received_total counter\n"' \
  '        "ejabberd_messages_received_total ~B\n"' \
  '        "# HELP ejabberd_stanzas_sent_total Total number of all XMPP stanzas (message, presence, iq) sent.\n"' \
  '        "# TYPE ejabberd_stanzas_sent_total counter\n"' \
  '        "ejabberd_stanzas_sent_total ~B\n"' \
  '        "# HELP ejabberd_stanzas_received_total Total number of all XMPP stanzas (message, presence, iq) received.\n"' \
  '        "# TYPE ejabberd_stanzas_received_total counter\n"' \
  '        "ejabberd_stanzas_received_total ~B\n",' \
  '        [Mem, Procs, Sessions, RegUsers, MsgSent, MsgRecv, StzSent, StzRecv]' \
  '    ),' \
  '    {200, [{<<"Content-Type">>, <<"text/plain; version=0.0.4">>}], Body};' \
  'process(_Path, _Request) ->' \
  '    {405, [], <<"Method Not Allowed">>}.' \
  > /tmp/src/mod_prometheus.erl \
  && EJABBERD_INC=$(ls -d /ejabberd_lib/ejabberd-*/include | head -n 1) \
  && ERL_LIBS=/ejabberd_lib erlc -I "$EJABBERD_INC" -o /tmp /tmp/src/mod_prometheus.erl

FROM ejabberd/ecs:latest@sha256:8ebff5b218e686d5dbd93850ea17556d5b70d4c15918c3613e9302a357798e0e

USER root
COPY --from=builder /tmp/mod_prometheus.beam /tmp/
RUN EJABBERD_EBIN=$(ls -d /home/ejabberd/lib/ejabberd-*/ebin | head -n 1) \
    && mv /tmp/mod_prometheus.beam "$EJABBERD_EBIN/" \
    && chown 9000:9000 "$EJABBERD_EBIN"/*.beam

USER ejabberd

EXPOSE 5222 5269 5280
