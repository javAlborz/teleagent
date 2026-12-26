import struct

from inventory import check, encode

ASK, ANSWER, START, NO_CREDIT = 0x81, 0x82, 0x83, 0x84
# An answer also carries what the agents wrote. The length field ends at 65535.
LIMITS = {ASK: 24576, ANSWER: 65535}


async def frame(reader):
    kind, length = struct.unpack('!BH', await reader.readexactly(3))
    check(length <= LIMITS.get(kind, 4096))
    return kind, await reader.readexactly(length)


async def send(writer, kind, value):
    data = value if isinstance(value, bytes) else encode(value)
    check(len(data) <= LIMITS.get(kind, 4096))
    writer.write(struct.pack('!BH', kind, len(data)) + data)
    await writer.drain()
