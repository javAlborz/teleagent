import struct

from inventory import check, encode

ASK, ANSWER, START, NO_CREDIT = 0x81, 0x82, 0x83, 0x84


async def frame(reader):
    kind, length = struct.unpack('!BH', await reader.readexactly(3))
    check(length <= (24576 if kind in (ASK, ANSWER) else 4096))
    return kind, await reader.readexactly(length)


async def send(writer, kind, value):
    data = value if isinstance(value, bytes) else encode(value)
    check(len(data) <= (24576 if kind in (ASK, ANSWER) else 4096))
    writer.write(struct.pack('!BH', kind, len(data)) + data)
    await writer.drain()
