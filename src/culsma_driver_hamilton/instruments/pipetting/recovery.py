"""Derive bounded Cancel recovery from the pinned SDK binary step records.

Only same-width recovery values change. Original catalog files stay untouched.
The existing recovery 1 (Cancel, resource title 370) enters HSL error handling;
recovery 2 (Abort) remains hidden. No repeat, exclude, bottom or continue recovery.
"""
from dataclasses import replace
from hashlib import sha256
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonMonitoringRecovery:
    def tokens(self, raw):
        marker = b'\x07(Errors'
        import re
        starts = [match.start() for match in re.finditer(re.escape(marker), raw)]
        if not starts:
            raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Expected pinned error tables')
        return [token for start in starts for token in self.error_table_tokens(raw, start)]

    def error_table_tokens(self, raw, start):
        """Keep absolute offsets when a wrapper contains detection and draw records."""
        offset, depth, result = start, 0, []
        while offset < len(raw):
            size = raw[offset]
            end = offset + 1 + size
            if end > len(raw):
                break
            try:
                value = raw[offset + 1:end].decode('ascii')
            except UnicodeError as error:
                raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Non-ASCII error token') from error
            result.append((offset + 1, value))
            offset = end
            if value.startswith('('): depth += 1
            if value == ')':
                depth -= 1
                if depth == 0: return result
        raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Unbalanced error table')

    def cancel_without_dialog(self, raw):
        archive = HamiltonNativeArchiveInteractor()
        archive.validate_checksum(raw)
        tokens = self.tokens(raw)
        changed = bytearray(raw)
        stack, errors, cancels = [], 0, 0
        for index, (offset, value) in enumerate(tokens):
            if value.startswith('('):
                stack.append(value[1:])
                if len(stack) == 2: errors += 1
            elif value == ')':
                stack.pop()
            elif value.startswith('3'):
                if index + 1 >= len(tokens):
                    raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Missing setting value')
                target, old = tokens[index + 1]
                replacement = None
                if len(stack) == 2 and value in {'3Infinite','3Timeout','3RepeatCount','3UseDefault','3AddRecovery'}:
                    replacement = '0'
                if len(stack) == 4 and stack[-2] == 'Recoveries':
                    if value == '3RecoveryDefault': replacement = '1' if stack[-1] == '1' else '0'
                    if value == '3RecoveryVisible': replacement = '1' if stack[-1] == '1' else '0'
                    if value == '3RecoveryTitle' and stack[-1] == '1':
                        if old != '370':
                            raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Cancel identity changed')
                        cancels += 1
                if replacement is not None:
                    if len(old) != 1 or old not in {'0','1'}:
                        raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Unexpected pinned value')
                    changed[target] = ord(replacement)
        if not errors or cancels != errors:
            raise MethodPreparationError('HAM_RECOVERY_TEMPLATE_INVALID', 'Every error requires Cancel')
        # Editing recovery fields invalidates the source CRC and validation marker.
        # Rebuild the native footer as a generated development artifact.
        footer = raw.rindex(b'\r\n* $$author=')
        return archive.wrap(bytes(changed[:footer]))

    def libraries(self, libraries):
        return tuple(replace(a, content=(raw := self.cancel_without_dialog(a.content)), sha256=sha256(raw).hexdigest())
            if a.name.endswith('.stp') and not a.name.startswith(('pipetting_sdk/MountedTraverse.', 'pipetting_sdk/Head96')) else a for a in libraries)
