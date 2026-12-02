"""Display-only progress from this attempt's already scoped VENUS trace."""
import re


class VenusRunProgress:
    @staticmethod
    def observe(lines):
        active, completed = [], []
        last, action, action_state, reported_at = None, None, None, None
        for line in lines:
            marker = re.search(r'USER\s*:\s*Trace - complete;\s*\[CULSMA_BATCH\] STEP_(BEGIN|RETURNED) (\S+)\s*$', line)
            native = re.search(r'^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?\s+)?(?:LIBRARY|[A-Z][A-Z0-9_]*)\s*:\s*(.*?) - (start|complete|error|failed);', line)
            if marker:
                state, step = marker.groups()
                if state == 'BEGIN':
                    if step not in active:
                        active.append(step)
                    action, action_state = None, None
                else:
                    active = [s for s in active if s != step]
                    if step not in completed:
                        completed.append(step)
                    last = step
            elif native and not re.search(r'\b(?:SYSTEM|USER)\s*:', line):
                action, action_state = native.groups()
            else:
                continue
            stamp = re.match(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?', line)
            reported_at = stamp[0] if stamp else None
        return {'source': 'vendor_trace', 'state': 'observed', 'current_steps': active,
                'last_completed_step': last, 'completed_count': len(completed),
                'action': action, 'action_state': action_state, 'reported_at': reported_at}
