# -*- coding: utf-8 -*-
"""真实无头浏览器（Chromium + Selenium）端到端 UI 回归测试：
1. 首页加载零 JS SEVERE 控制台报错；
2. 管理员登录，校验云端状态栏与顶部批次切换；
3. 创建新批次 -> 上传真实 F502 .xls + 托盘表 -> 点击「一键全流程排产（4 阶段）」；
4. 看板校验真实 KPI（原料数 21、总切割次数 247）、真实托盘需求日期（2026-12-）与甘特图渲染；
5. 工人报工页校验分页（208 条分 3 页，首页 100 行，翻页正常）、切换「工位卡片」视图、扫码枪自动报工。

注：若在受管沙箱容器内运行且 Chromium 策略（URLBlocklist）屏蔽本地回环地址，脚本会自动识别并安全跳过。
"""
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import auth as auth_mod

try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    _SELENIUM_READY = True
    _SELENIUM_ERR = ''
except ImportError as exc:  # selenium 是可选端到端测试依赖，缺失时优雅跳过，不影响 CI 其余用例
    _SELENIUM_READY = False
    _SELENIUM_ERR = str(exc)

from server import app as srv_app


def _find_chrome_and_driver():
    chrome = shutil.which('chromium') or shutil.which('google-chrome') or shutil.which('chromium-browser')
    driver = shutil.which('chromedriver')
    return chrome, driver


def main():
    if not _SELENIUM_READY:
        print('SKIP: 未安装 selenium（可选端到端测试依赖，不影响主功能）：%s' % _SELENIUM_ERR)
        return
    chrome_bin, driver_bin = _find_chrome_and_driver()
    if not chrome_bin:
        print('SKIP: 未检测到 chromium / google-chrome')
        return

    for k in ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY'):
        os.environ.pop(k, None)
    os.environ['NO_PROXY'] = '127.0.0.1,localhost'

    tmp = tempfile.mkdtemp(prefix='aps_browser_e2e_')
    orig_storage = srv_app.STORAGE
    orig_db = srv_app.DB_PATH
    os.environ['APS_ACCESS_LOG'] = 'off'
    httpd = None
    driver = None
    try:
        srv_app.STORAGE = tmp
        srv_app.DB_PATH = os.path.join(tmp, 'aps.db')
        srv_app.init_db()

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), srv_app.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base_url = 'http://localhost:%d' % port

        opts = Options()
        opts.binary_location = chrome_bin
        opts.page_load_strategy = 'eager'
        opts.add_argument('--headless=new')
        opts.add_argument('--no-sandbox')
        opts.add_argument('--disable-dev-shm-usage')
        opts.add_argument('--window-size=1440,900')
        opts.add_argument('--no-proxy-server')
        opts.add_argument('--proxy-bypass-list=*')
        opts.set_capability('goog:loggingPrefs', {'browser': 'ALL'})
        if driver_bin:
            driver = webdriver.Chrome(service=Service(driver_bin), options=opts)
        else:
            driver = webdriver.Chrome(options=opts)

        wait = WebDriverWait(driver, 25)

        # 1. Open home page and sign in via browser fetch (sets HttpOnly session cookie natively)
        driver.get(base_url + '/')
        body_txt = (driver.find_element(By.TAG_NAME, 'body').text or '')
        if 'This page is blocked' in body_txt or 'ERR_BLOCKED_BY_ADMINISTRATOR' in driver.page_source:
            print('SKIP: 当前环境 Chromium 受管策略屏蔽本地回环页面（请在本地/CI 非受限浏览器环境执行）')
            return
        wait.until(EC.presence_of_element_located((By.ID, 'chipCloud')))
        login_res = driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            fetch('/api/auth/login', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-APS-Client': '1'},
                body: JSON.stringify({email: arguments[0], password: arguments[1]})
            }).then(r => r.json()).then(j => done(j)).catch(e => done({ok: false, error: e.message}));
        """, auth_mod.ADMIN_EMAIL, auth_mod.ADMIN_INIT_PWD)
        assert login_res and login_res.get('ok'), login_res
        driver.refresh()

        wait.until(lambda d: '云端' in (d.find_element(By.ID, 'chipCloud').text or ''))
        print('PASS 首页加载与云端登录态就绪')

        # 1b. Verify default Home Dashboard renders, then switch to Cutting page for cutting E2E
        wait.until(EC.presence_of_element_located((By.ID, 'homeTierSeg')))
        driver.execute_script("EXC.switchPage('cutting');")

        # 2. Create a new batch via JS helper and verify top batch dropdown updates
        batch_id = 'UI-E2E-01'
        driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            createBatchCloud(arguments[0], 'ws_carbon')
              .then(() => syncCloudBatch(CLOUD.batch))
              .then(() => done('OK'))
              .catch(e => done('ERR:' + e.message));
        """, batch_id)
        wait.until(lambda d: d.find_element(By.ID, 'topBatchSelect').get_attribute('value') == batch_id)
        print('PASS 顶部新建并切换批次', batch_id)

        # 3. Navigate to Import view and upload real F502 .xls + tray .xlsx via file inputs
        driver.find_element(By.CSS_SELECTOR, '.nav-item[data-view="import"]').click()
        wait.until(EC.presence_of_element_located((By.ID, 'file-nesting')))
        driver.find_element(By.ID, 'file-nesting').send_keys(os.path.join(ROOT, 'F502套料清单J001.xls'))
        time.sleep(0.6)
        driver.find_element(By.ID, 'file-tray').send_keys(os.path.join(ROOT, 'F502托盘需求计划.xlsx'))
        time.sleep(0.8)
        print('PASS 前端上传原始 .xls 与托盘需求计划')

        # 4. Navigate to Output view and click 一键全流程排产（4 阶段）
        driver.find_element(By.CSS_SELECTOR, '.nav-item[data-view="output"]').click()
        btn_all = wait.until(EC.element_to_be_clickable((By.ID, 'btnRunAllStages')))
        btn_all.click()
        wait.until(lambda d: '(实时)' in (d.find_element(By.ID, 'chipCloud').text or ''))
        print('PASS 一键四阶段全流程排产完成并切为实时看板')

        # 5. Dashboard KPI + real 托盘齐套 due dates + Gantt chart
        driver.find_element(By.CSS_SELECTOR, '.nav-item[data-view="dashboard"]').click()
        wait.until(lambda d: '21' in d.find_element(By.ID, 'kpis').text and '247' in d.find_element(By.ID, 'kpis').text)
        tray_txt = driver.find_element(By.ID, 'trayStatus').text
        assert '2026-12-' in tray_txt, tray_txt
        print('PASS 看板 KPI 与真实托盘需求日期渲染正常')

        # 6. Worker Report view: pagination (208 rows -> 100 on page 1), card view, barcode scan auto-report
        driver.find_element(By.CSS_SELECTOR, '.nav-item[data-view="report"]').click()
        wait.until(EC.presence_of_element_located((By.ID, 'reportPager')))
        tr_p1 = driver.find_elements(By.CSS_SELECTOR, '#reportTable tbody tr')
        assert len(tr_p1) == 100, len(tr_p1)
        driver.find_element(By.ID, 'repNext').click()
        time.sleep(0.3)
        pager_txt = driver.find_element(By.ID, 'reportPager').text
        assert '第 2 / 3 页' in pager_txt, pager_txt
        print('PASS 工人报工大数据分页正常（208 条 -> 100/页，翻页正常）')

        # Switch to card view
        driver.find_element(By.CSS_SELECTOR, '#reportViewToggle [data-rview="card"]').click()
        wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, '#reportCards .rc-card')) > 0)
        print('PASS 工位卡片视图切换正常')

        # Barcode scan auto-complete
        first_raw = driver.execute_script("return (activeSeed()['派工明细'] || [])[0]['原料编号'];")
        scan_inp = driver.find_element(By.ID, 'fScanInput')
        scan_inp.send_keys(first_raw + Keys.ENTER)
        wait.until(lambda d: '已报工 1 条' in (d.find_element(By.ID, 'reportCount').text or ''))
        print('PASS 扫码枪自动完工报工生效（已报工 1 条）')

        # 7. Check browser console logs for any JS SEVERE errors
        logs = [e for e in driver.get_log('browser') if e.get('level') == 'SEVERE' and 'favicon' not in str(e.get('message'))]
        assert not logs, 'Browser console SEVERE errors: %r' % (logs,)
        print('PASS 浏览器控制台零 SEVERE 报错')
        print('ALL BROWSER E2E TESTS PASSED!')
    finally:
        if driver:
            driver.quit()
        if httpd:
            httpd.shutdown()
        srv_app.STORAGE = orig_storage
        srv_app.DB_PATH = orig_db
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
