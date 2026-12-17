"""Offline demonstration. Synthetic data, loopback only, no execution or writes."""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path(__file__).resolve().parent
PAGE = HOME / '14_flow/desktop/index.html'


def snapshot():
    now = time.time()
    plan = dict(id='P-'+'a'*10, revision='a'*64, body=dict(title='合成样例 · 一致性验证',
                topic='fixture', source='demo', question='两组样例相同吗？'), state='APPROVED')
    job = dict(id='fixture', state='FINISHED', outcome=dict(status='COMPLETE', findings=[],
               summary='示例检查通过', metrics={}, next_steps=[]))
    row = dict(id=plan['id'], revision=plan['revision'], title=plan['body']['title'],
               phase='COMPLETE', review='APPROVED', jobs=[job], notes=[], hypotheses=[],
               design={}, critique=dict(verdict='REVIEW', blockers=[]))
    run = dict(id=job['id'], plan=plan['id'], done=3, total=3, alerts=[], ended=now-30,
               kind='managed', scope='DEMO', state='FINISHED', exit_code=0)
    return dict(ts=now, remote_clock=now, plans=[plan], runs=[run], curves=[],
                watch=dict(ts=now, active={}, recent=[]), flow=dict(ts=now,items=[row]),
                evidence=dict(claims=[dict(text='合成样例的 3 次核对一致。此页仅作演示。', scope='开发集',
                                            source='demo.py',checks=['fixture'])]),
                hw=dict(gpus=[], cores=1, logical=1, limit=1, cpu_load=0, free_gib=1),
                triage=dict(version='demo', major=0, pending=0, verified=0),
                bridge=dict(connected=True, received=now, clock=now, reg='演示未连接', regok=True))


class Demo(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/':
            body = PAGE.read_bytes().replace(b'<body>', '<body><aside style="text-align:center">合成演示 · 只读</aside>'.encode())
            mime = 'text/html'
        elif self.path == '/data':
            body = json.dumps(snapshot()).encode()
            mime = 'application/json'
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header('Content-Type', mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18800)
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), Demo) as server:
        print('http://127.0.0.1:%s/' % server.server_port, flush=True)
        server.serve_forever()
