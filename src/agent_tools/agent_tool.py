"""Shared entry point for the individual agent-facing tools."""
import argparse
import json
import sys
import time

import agent_cli


def main(operation, argv=None):
    parser = argparse.ArgumentParser(description=agent_cli.OPERATIONS[operation]['description'])
    parser.add_argument('--input', help='UTF-8 JSON input file; default stdin')
    parser.add_argument('--pretty', action='store_true', help='Indent the JSON response')
    parser.add_argument('--describe', action='store_true', help='Describe this tool and its arguments')
    parser.add_argument('--progress', action='store_true', help='Report search progress to stderr')
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8')
        except (AttributeError, OSError):
            pass
    agent_cli.log_call('start', operation)
    try:
        if args.describe:
            request = {'operation': 'describe', 'arguments': {'operation': operation}}
        else:
            if args.input:
                with open(args.input, encoding='utf-8-sig') as file:
                    data = json.load(file)
            else:
                data = json.load(sys.stdin)
            if not isinstance(data, dict):
                raise ValueError('Input must be a JSON object')
            # A simple object is the arguments; the envelope form additionally
            # permits request_id and limits without reserving argument names.
            if 'arguments' in data:
                unknown = set(data) - {'arguments', 'limits', 'request_id', 'interface_version', 'output'}
                if unknown:
                    raise ValueError('Unknown envelope keys: ' + ', '.join(sorted(unknown)))
                request = dict(data, operation=operation)
            else:
                request = {'operation': operation, 'arguments': data}
        progress = None
        if args.progress:
            last_progress = [0.0]

            def progress(message, details=None):
                text = str(message).replace('\r', ' ').replace('\n', ' ').strip()[:400]
                if not text:
                    return
                details = details if isinstance(details, dict) else {}
                is_page = '请求第' in text and '页' in text
                important = is_page or any(word in text for word in ('完成', '失败', '单独获取', '建立', '写入', '刷新'))
                now = time.monotonic()
                if not important and now - last_progress[0] < 1.0:
                    return
                last_progress[0] = now
                suffix = []
                stage = details.get('stage')
                if isinstance(stage, str) and stage and stage not in text:
                    suffix.append(stage[:120])
                page, pages = details.get('page'), details.get('pages')
                if type(page) is int and page >= 0 and not is_page:
                    page_number = page + 1
                    suffix.append(f'第 {page_number}' + (f'/{pages}' if type(pages) is int and pages > 0 else '') + ' 页')
                scanned, total = details.get('scanned'), details.get('total')
                done, work_total = details.get('done'), details.get('work_total')
                if type(scanned) is int and scanned >= 0:
                    suffix.append(f'已扫描 {scanned}' + (f'/{total}' if type(total) is int and total > 0 else ''))
                elif type(done) is int and done >= 0:
                    suffix.append(f'进度 {done}' + (f'/{work_total}' if type(work_total) is int and work_total > 0 else ''))
                hits = details.get('hits')
                if type(hits) is int and hits >= 0:
                    suffix.append(f'命中 {hits}')
                line = '[进度] ' + text + (f'（{"；".join(suffix)}）' if suffix else '')
                try:
                    print(line, file=sys.stderr, flush=True)
                except (OSError, ValueError):
                    pass
        response = agent_cli.run_request(request, progress=progress)
    except (ValueError, OSError) as exc:
        response = agent_cli._error_response(None, operation, 'invalid_request', str(exc), time.monotonic())
    agent_cli.log_call('finish', operation, response)
    print(json.dumps(agent_cli._clean(response), ensure_ascii=False, allow_nan=False,
                     indent=2 if args.pretty else None))
    if response['status'] == 'error':
        return 1 if response['error']['code'] in ('invalid_request', 'unknown_operation') else 2
    return 0
