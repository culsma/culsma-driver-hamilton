"""Observed VENUS archive framing, length-prefixed strings and CRC; no vendor I/O."""
import re
import struct
import zlib
from ..layout_models import HamiltonNativeSection
from ..models import MethodPreparationError


class HamiltonNativeArchiveInteractor:
    header = bytes.fromhex("0300010004000000")

    def read_string(self, content: bytes, offset: int) -> tuple[str, int]:
        if type(offset) is not int or offset < 0:
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Invalid native string offset")
        try:
            size = content[offset]
            offset += 1
            if size == 255:
                size = struct.unpack_from("<H", content, offset)[0]
                offset += 2
                if size == 65535:
                    size = struct.unpack_from("<I", content, offset)[0]
                    offset += 4
            if size > 1024 * 1024 or offset + size > len(content):
                raise ValueError("Invalid string size")
            return content[offset:offset + size].decode("latin1"), offset + size
        except (IndexError, struct.error, ValueError) as error:
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Truncated native string") from error

    def write_string(self, value: str) -> bytes:
        try:
            raw = value.encode("latin1")
        except (UnicodeError, AttributeError) as error:
            raise MethodPreparationError("HAM_NATIVE_STRING_INVALID", "Native Latin-1 string required") from error
        if len(raw) > 1024 * 1024 or "\x00" in value:
            raise MethodPreparationError("HAM_NATIVE_STRING_INVALID", "Native string too long or contains NUL")
        if len(raw) < 255:
            return bytes([len(raw)]) + raw
        if len(raw) < 65535:
            return b"\xff" + struct.pack("<H", len(raw)) + raw
        return b"\xff\xff\xff" + struct.pack("<I", len(raw)) + raw

    def read_section(self, content: bytes, offset: int) -> tuple[HamiltonNativeSection, int]:
        name, offset = self.read_string(content, offset)
        try:
            version, count = struct.unpack_from("<HI", content, offset)
        except struct.error as error:
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Truncated section") from error
        offset += 6
        if count > 100000:
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Too many native fields")
        fields, keys = [], set()
        for _ in range(count):
            key, offset = self.read_string(content, offset)
            value, offset = self.read_string(content, offset)
            if key in keys:
                raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Duplicate native key: " + key)
            keys.add(key)
            fields.append((key, value))
        return HamiltonNativeSection(name, version, tuple(fields)), offset

    def write_section(self, section: HamiltonNativeSection) -> bytes:
        if len(dict(section.fields)) != len(section.fields):
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Duplicate native key")
        raw = self.write_string(section.name) + struct.pack("<HI", section.version, len(section.fields))
        return raw + b"".join(self.write_string(k) + self.write_string(v) for k, v in section.fields)

    def validate_checksum(self, content: bytes) -> None:
        match = re.search(rb"\r\n\* \$\$author=[^\r\n]*?\$\$checksum=([0-9a-f]{8})\$\$length=([0-9]{3})\$\$$", content)
        if match is None or zlib.crc32(content[:match.start(1)]) != int(match[1], 16):
            raise MethodPreparationError("HAM_NATIVE_CHECKSUM_INVALID", "Invalid native archive CRC")
        # Native length includes the line-ending prefix.
        if int(match[2]) != len(content) - match.start():
            raise MethodPreparationError("HAM_NATIVE_CHECKSUM_INVALID", "Invalid native footer length")

    def definition(self, content: bytes, expected: str) -> dict[str, str]:
        if len(content) < 8 or content[:4] not in (bytes.fromhex("02000100"), bytes.fromhex("03000100")):
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Unsupported native archive header")
        count = struct.unpack_from('<I', content, 4)[0]
        if not 1 <= count <= 16:
            raise MethodPreparationError("HAM_NATIVE_ARCHIVE_INVALID", "Unsupported definition section count")
        self.validate_checksum(content)
        matches, offset = [], 8
        for _ in range(count):
            section, offset = self.read_section(content, offset)
            if section.name == expected:
                matches.append(section)
        if len(matches) != 1:
            raise MethodPreparationError("HAM_NATIVE_DEFINITION_INVALID", "Expected " + expected)
        return dict(matches[0].fields)

    def wrap(self, body: bytes) -> bytes:
        # Deterministic development artifact; no vendor signature or validation claim.
        prefix = b"\r\n* $$author=Culsma$$valid=0$$time=2026-10-21 00:00$$checksum="
        checksum = f"{zlib.crc32(body + prefix):08x}".encode()
        footer = prefix + checksum + b"$$length=000$$"
        footer = footer.replace(b"length=000", f"length={len(footer):03d}".encode())
        return body + footer
