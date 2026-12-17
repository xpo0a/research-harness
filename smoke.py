"""Run in a fresh checkout with Python 3.10+, optionally add --browser with Playwright."""
from http.client import HTTPConnection
import json
import sys
from threading import Thread
import demo


def verify(browser=False):
    server = demo.ThreadingHTTPServer(('127.0.0.1', 0), demo.Demo)
    t = Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        conn = HTTPConnection(*server.server_address, timeout=5)
        for method, path, status in [('GET','/',200),('GET','/data',200),('POST','/review',501)]:
            conn.request(method, path)
            response = conn.getresponse()
            data = response.read()
            assert response.status == status
            if path == '/data':
                assert json.loads(data)['runs'][0]['id']=='fixture'
        if browser:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                try:
                    b = p.chromium.launch()
                except Exception:
                    b = p.chromium.launch(channel='msedge')
                page = b.new_page()
                errors=[]
                page.on('pageerror', lambda e:errors.append(str(e)))
                page.set_default_timeout(3500)
                page.goto('http://127.0.0.1:%s/' % server.server_port)
                page.locator('#digest h2').first.wait_for()
                assert page.locator('#digest h2').count()==4
                assert '3 次核对一致' in page.locator('#digest').inner_text()
                for section in ['runs','flow','review','alerts','home']:
                    page.locator('nav [data-page='+section+']').click()
                assert not errors, errors
                b.close()
    finally:
        server.shutdown()
        t.join()
        server.server_close()
    print('OK read-only demo')


if __name__ == '__main__':
    verify('--browser' in sys.argv)
