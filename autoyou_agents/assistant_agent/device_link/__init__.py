# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""The Assistant agent's device service: small voice devices on the home network.

An ESP32 speaker running ``autoyou-esp32`` (or stock XiaoZhi firmware, when the
owner allows it) pairs with this computer by a six-digit code, without any
account, and talks to the same Assistant agent as the owner's phones. The wire
contract is documented in ``PROTOCOL.md`` beside this module.

The service runs inside the server process (it needs speech recognition, the
voice and the wake arbiter) and is off until an administrator on this computer
turns it on.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"
