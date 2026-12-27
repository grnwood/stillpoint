"""Real Chromium loopback UX + synthetic IndexedDB transaction checks."""
import functools
import http.server
import os
from pathlib import Path
import tempfile
import threading
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parent
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_): pass

def main():
    server = http.server.ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Quiet,directory=str(ROOT)))
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    origin=f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as p,tempfile.TemporaryDirectory() as profile:
            def launch():
                return p.chromium.launch_persistent_context(profile,executable_path=os.environ.get("CHROMIUM_EXECUTABLE"),headless=True,viewport={"width":390,"height":844},color_scheme="light")
            ctx=launch()
            try:
                page=ctx.new_page()
                page.goto(origin+"/ux/")
                page.get_by_role("heading",name="Home",exact=True).wait_for()
                errors=[]
                page.on("pageerror",lambda err:errors.append(str(err)))
                assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                screenshot_dir=os.environ.get("SCREENSHOT_DIR")
                def shot(name):
                    if screenshot_dir:
                        Path(screenshot_dir).mkdir(parents=True,exist_ok=True)
                        page.screenshot(path=str(Path(screenshot_dir)/f"{name}.png"),style="#toast{visibility:hidden}")
                shot("home")
                page.get_by_role("button",name="Tasks",exact=True).click()
                page.get_by_role("heading",name="Tasks",exact=True).wait_for()
                shot("tasks")
                page.get_by_role("button",name="Complete Pick up ingredients").click()
                page.get_by_role("button",name="Completed",exact=True).click()
                assert page.get_by_role("button",name="Reopen Pick up ingredients").count()==1
                print("PASS task completion reflected in Completed")
                page.get_by_label("Vaults",exact=True).select_option("Work")
                assert page.get_by_role("button",name="Reopen Pick up ingredients").count()==0
                page.get_by_label("Vaults",exact=True).select_option("all")
                page.get_by_role("button",name="New capture").click()
                page.get_by_role("button",name="Note",exact=True).click()
                page.get_by_label("Content").fill("Synthetic new note")
                page.get_by_role("button",name="+ Audio").click()
                shot("capture")
                page.get_by_role("button",name="Keep draft").click()
                page.get_by_role("button",name="New capture").click()
                assert page.get_by_label("Content").input_value()=="Synthetic new note"
                page.get_by_role("button",name="Save locally (demo)").click()
                page.get_by_role("button",name="Home",exact=True).click()
                page.get_by_role("button",name="Open notes").click()
                shot("notes")
                page.get_by_role("button",name="Personal · Quick Notes Synthetic new note",exact=False).click()
                page.get_by_role("button",name="Promote / move").click()
                page.get_by_role("button",name="Move to page (demo)").click()
                assert page.get_by_role("button",name="Personal · Quick Notes Synthetic new note",exact=False).count()==0
                print("PASS capture draft resume, classification, promotion")
                page.get_by_role("button",name="Journal",exact=True).click()
                shot("journal")
                page.get_by_role("button",name="Page",exact=True).click()
                assert page.locator("pre").count()==1
                page.get_by_role("button",name="Vault",exact=True).click()
                assert page.get_by_role("button",name="Root",exact=True).count()==1
                shot("vault")
                page.get_by_role("button",name="Settings").click()
                page.get_by_role("button",name="Lock",exact=True).first.click()
                page.get_by_role("button",name="Close").click()
                assert page.get_by_text("This vault is locked.").count()==1
                page.get_by_role("button",name="Home",exact=True).click()
                assert page.get_by_text("Home projects",exact=True).count()==0
                page.get_by_role("button",name="Customize dashboard").click()
                page.get_by_label("Overdue",exact=True).uncheck()
                page.get_by_role("button",name="Done",exact=True).click()
                assert page.get_by_role("heading",name="Overdue",exact=True).count()==0
                assert not errors,errors
                print("PASS vault filtering, locked content hidden, journal and dashboard")
                page.goto(origin+"/outbox-probe.html")
                page.wait_for_function("window.probe")
                page.evaluate("probe.setup()")
                assert page.evaluate("probe.save(0,1,'first')")=="saved"
                assert page.evaluate("probe.save(1,2,'aborted',true)")=="aborted"
                state=page.evaluate("probe.state()")
                assert state["draft"]=={"text":"first","revision":1}
                assert state["intent"]["revision"]==1
                assert state["fields"]==["ciphertext","nonce","version"]
                print("PASS actual IndexedDB atomic draft/outbox rollback")
                second=ctx.new_page()
                second.goto(origin+"/outbox-probe.html")
                second.wait_for_function("window.probe")
                # Dispatch from two separate pages before awaiting either result.
                page.evaluate("window.race=probe.save(1,2,'tab one'); undefined")
                second.evaluate("window.race=probe.save(1,2,'tab two'); undefined")
                assert sorted([page.evaluate("race"),second.evaluate("race")])==["conflict","saved"]
                page.evaluate("probe.acknowledge(1)")
                assert page.evaluate("probe.state()")["intent"]["revision"]==2
                print("PASS two-tab revision guard, stale receipt does not discard pending edit")
            finally:ctx.close()
            ctx=launch()
            try:
                page=ctx.new_page()
                page.goto(origin+"/outbox-probe.html")
                page.wait_for_function("window.probe")
                state=page.evaluate("probe.state()")
                assert state["draft"]["revision"]==state["intent"]["revision"]==2
                assert state["receipt"]==1
                page.evaluate("probe.acknowledge(2)")
                assert page.evaluate("probe.state()").get("intent") is None
                print("PASS fresh browser process retains encrypted pending intent and receipt; correct ack clears intent")
            finally:ctx.close()
    finally:
        server.shutdown();server.server_close();thread.join()
if __name__=="__main__":main()
