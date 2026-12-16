"""Headless JSON CLI over the existing EDF search core; no GUI or Tk import.

One request per process: UTF-8 JSON on stdin (or --input FILE), one JSON
envelope on stdout, diagnostics on stderr. Machine keys/codes are English;
human-facing note text follows the search core (currently Chinese).
"""
import argparse
import json
import sys
import time
from pathlib import Path

# The search core lives in src; the agent interface stays in this subfolder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app_metadata
import search_page_cache
from agent_tools.handlers import OPERATIONS, log_call
from agent_tools.protocol import (COMPACT, DEFAULT_RETURN_ROWS, INTERFACE_VERSION, MAX_RETURN_ROWS,
                                  _Deadline, _clean)
from agent_tools.validation import _limit

_REUSABLE_SEARCHES = frozenset({
    'search_systems', 'search_stations', 'search_carrier_parking',
    'search_engineer_shopping', 'search_waypoint_route',
})


def _error_response(request_id, operation, code, message, started, retryable=None, error_type=None):
    error = dict(code=code, message=message)
    if retryable is not None:
        error['retryable'] = retryable
    if error_type:
        error['exception_type'] = error_type
    return dict(interface_version=INTERFACE_VERSION,
                application_version=app_metadata.PROJECT_VERSION,
                operation=_clean(operation), request_id=_clean(request_id), status='error',
                error=error, timings=dict(seconds=round(time.monotonic() - started, 3)))


def _cancelled_response(request_id, operation, started):
    return dict(interface_version=INTERFACE_VERSION,
                application_version=app_metadata.PROJECT_VERSION,
                operation=operation, request_id=_clean(request_id), status='cancelled',
                coverage=dict(complete=False,
                              reason='Stopped by the deadline or a stop signal before completing; '
                                     'no verified results are reported.'),
                timings=dict(seconds=round(time.monotonic() - started, 3)))


def run_request(request, progress=None, candidate_callback=None):
    started = time.monotonic()
    if not isinstance(request, dict):
        return _error_response(None, None, 'invalid_request', 'Request must be a JSON object.', started)
    operation = request.get('operation')
    request_id = request.get('request_id')
    if request.get('interface_version', INTERFACE_VERSION) != INTERFACE_VERSION:
        return _error_response(request_id, operation, 'invalid_request',
                               f"interface_version must be {INTERFACE_VERSION!r}.", started)
    spec = OPERATIONS.get(operation) if isinstance(operation, str) else None
    if spec is None:
        return _error_response(request_id, operation, 'unknown_operation',
                               f'Unknown operation {operation!r}; see capabilities.', started)
    if not isinstance(request.get('arguments', {}), dict):
        return _error_response(request_id, operation, 'invalid_request',
                               'arguments must be a JSON object.', started)
    arguments = dict(request.get('arguments', {}))
    limits = request.get('limits', {})
    if not isinstance(limits, dict):
        return _error_response(request_id, operation, 'invalid_request',
                               'limits must be a JSON object.', started)
    deadline = None
    try:
        return_rows = _limit(limits, 'return_rows', DEFAULT_RETURN_ROWS, 1, MAX_RETURN_ROWS)
        deadline = _Deadline(limits.get('deadline_seconds'))
        fields = limits.get('fields')
        if fields is not None and (not isinstance(fields, list) or not fields
                                   or any(not isinstance(key, str) or not key for key in fields)):
            raise ValueError('limits.fields must be a non-empty list of non-empty row-key strings')
        output = request.get('output', 'standard')
        if output not in ('compact', 'standard', 'full'):
            raise ValueError('output must be compact, standard or full')
        if output == 'compact' and fields is None:
            fields = COMPACT
        arguments.update(stop=deadline.event, return_rows=return_rows, fields=fields)
        arguments.pop('candidate_callback', None)
        if operation == 'search_hge' and candidate_callback is not None:
            arguments['candidate_callback'] = candidate_callback
        if operation in ('search_full_outfitting', 'search_carrier_parking'):
            arguments.pop('progress', None)
            if progress is not None:
                arguments['progress'] = progress
        ttl = _limit(limits, 'reuse_seconds', 30, 0, 30)
        pages = search_page_cache.CandidatePages(ttl) if ttl and operation in _REUSABLE_SEARCHES else None
        token = search_page_cache.current.set(pages)
        try:
            payload, status, coverage, extras = spec['run'](arguments)
        finally:
            search_page_cache.current.reset(token)
        if pages is not None:
            coverage['page_reuse'] = dict(hits=pages.hits, max_age_seconds=round(pages.oldest, 3),
                                          ttl_seconds=ttl)
    except (KeyboardInterrupt, InterruptedError):
        return _cancelled_response(request_id, operation, started)
    except json.JSONDecodeError as exc:
        return _error_response(request_id, operation, 'operation_failed', str(exc), started,
                               retryable=True, error_type=type(exc).__name__)
    except ValueError as exc:
        return _error_response(request_id, operation, 'invalid_request', str(exc), started)
    except Exception as exc:
        retryable = isinstance(exc, OSError)
        return _error_response(request_id, operation, 'operation_failed', str(exc), started,
                               retryable=retryable, error_type=type(exc).__name__)
    finally:
        if deadline is not None:
            deadline.cancel()
    response = dict(interface_version=INTERFACE_VERSION,
                    application_version=app_metadata.PROJECT_VERSION,
                    operation=operation, request_id=request_id, status=status,
                    coverage=coverage,
                    timings=dict(seconds=round(time.monotonic() - started, 3)))
    response.update(payload)
    response.update({key: value for key, value in extras.items() if value})
    return _clean(response)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--input', help='UTF-8 JSON request file; default stdin')
    parser.add_argument('--pretty', action='store_true', help='Indent the stdout envelope')
    parser.add_argument('--stream-hge', action='store_true', help='Output HGE candidates and final envelope as JSON Lines')
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if args.input:
        with open(args.input, encoding='utf-8-sig') as file:
            text = file.read()
    else:
        text = sys.stdin.read()
    try:
        request = json.loads(text)
    except ValueError as exc:
        log_call('start', None)
        response = _error_response(None, None, 'invalid_request',
                                   f'Request is not valid JSON: {exc}', time.monotonic())
    else:
        operation = request.get('operation') if isinstance(request, dict) else None
        log_call('start', operation if isinstance(operation, str) else None)
        def candidate(row):
            event = dict(event='candidate', operation='search_hge', request_id=_clean(request.get('request_id')),
                         result=row)
            sys.stdout.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n')
            sys.stdout.flush()
        response = run_request(request, candidate_callback=candidate if args.stream_hge else None)
    log_call('finish', response.get('operation'), response)
    if args.stream_hge:
        output = dict(event='final', response=response)
    else:
        output = response
    indent = 2 if args.pretty and not args.stream_hge else None
    try:
        text = json.dumps(output, ensure_ascii=False, allow_nan=False, indent=indent)
    except ValueError:
        # Invalid envelopes can echo a non-finite request_id before normal cleanup.
        text = json.dumps(_clean(output), ensure_ascii=False, allow_nan=False, indent=indent)
    sys.stdout.write(text + '\n')
    if response.get('status') == 'error':
        return 1 if response['error']['code'] in ('invalid_request', 'unknown_operation') else 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
