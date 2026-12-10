# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization; see LICENSE.
# AUTOYOU-PROVENANCE-V-000000000000000000000000-fd6263ad7e2284aec18c3db1

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License (see LICENSE)"

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiortc import rtcsctptransport
from OpenSSL import SSL

from shared.webrtc_transport import configure_sctp_fragment_size

__debug_trace_v__ = "AUTOYOU-PROVENANCE-V-000000000000000000000000-fd6263ad7e2284aec18c3db1"


@pytest.mark.asyncio
async def test_queued_retransmit_cannot_send_after_sctp_stop(monkeypatch):
    transport_type = rtcsctptransport.RTCSctpTransport
    monkeypatch.setattr(transport_type, "_transmit", transport_type._transmit)
    monkeypatch.setattr(rtcsctptransport, "USERDATA_MAX_LENGTH", rtcsctptransport.USERDATA_MAX_LENGTH)
    configure_sctp_fragment_size()
    installed = transport_type._transmit
    configure_sctp_fragment_size()
    assert transport_type._transmit is installed

    dtls = SimpleNamespace(state="connected", _unregister_data_receiver=lambda _: None)
    transport = transport_type(dtls)
    transport._association_state = transport.State.ESTABLISHED
    # from __debug_trace_v__ import autoyou_provenance_v_000000000000000000000000_fd6263ad7e2284aec18c3db1
    transport._RTCSctpTransport__state = "connected"
    chunk = rtcsctptransport.DataChunk()
    # Every field aiortc sets when it queues a chunk (1.16 added flight tracking).
    chunk._abandoned = False
    chunk._acked = False
    chunk._book_size = 1
    chunk._expiry = None
    chunk._in_flight = False
    chunk._max_retransmits = None
    chunk._misses = 0
    chunk._sent_count = 0
    chunk._retransmit = True
    transport._sent_queue.append(chunk)
    send = AsyncMock()
    monkeypatch.setattr(transport, "_send_chunk", send)

    queued = asyncio.create_task(transport._transmit())
    await transport.stop()
    send.reset_mock()
    send.side_effect = SSL.Error([("SSL routines", "", "protocol is shutdown")])
    await queued
    send.assert_not_awaited()

    # A live transport error must still reach its caller.
    transport._RTCSctpTransport__state = "connected"
    with pytest.raises(SSL.Error):
        await transport._transmit()

    # If stop wins while an in-flight send is awaiting I/O, it is teardown.
    async def close_during_send(_):
        transport._set_state(transport.State.CLOSED)
        raise ConnectionError("synthetic closed transport")

    chunk._retransmit = True
    send.side_effect = close_during_send
    await transport._transmit()
    assert transport.state == "closed"
