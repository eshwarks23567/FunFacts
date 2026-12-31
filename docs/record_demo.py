"""Record the demo video against a running copy: python docs/record_demo.py http://127.0.0.1:8200 ADMIN_TOKEN out_folder"""
import sys

from playwright.sync_api import sync_playwright

url, token, out = sys.argv[1:4]
CAPTION = """t => { let e = document.getElementById('cap'); if (!e) { e = document.createElement('div'); e.id = 'cap'; document.body.append(e);
  e.style.cssText = 'position:fixed;left:0;right:0;bottom:0;padding:16px 28px;background:#16211c;color:#fff;font:21px/1.4 system-ui;z-index:9'; } e.textContent = t; }"""
with sync_playwright() as p:
    b = p.chromium.launch()
    c = b.new_context(viewport={"width": 1280, "height": 800}, record_video_dir=out, record_video_size={"width": 1280, "height": 800})
    g = c.new_page()
    answers = ["Checking the withdrawal for the demo", token]
    g.on("dialog", lambda d: d.accept(answers.pop(0)))

    def say(text, seconds=5):
        g.evaluate(CAPTION, text)
        g.wait_for_timeout(seconds * 1000)

    def fetch(topic, button="Get 3 facts"):
        g.fill("#read [name=topic]", topic)
        g.click(f"#read button:text('{button}')")
        g.wait_for_timeout(1200)

    g.goto(url)
    say("A topic goes in. Only facts that a source proves come out, for readers aged 6 to 12.")
    g.fill("#make [name=topic]", "")
    g.type("#make [name=topic]", "narwhal", delay=120)
    g.click("#make button")
    say("A live run: find the Wikipedia page, draft facts with quotes, check them in code, then have a second model judge them.", 1)
    g.wait_for_function("/kept|busy|limit/.test(document.querySelector('#makeSays').textContent)", timeout=150000)
    say("Done. The page shows how many were kept, and what the whole run cost.", 6)
    g.click("#kept summary")
    say("Each fact shows its proof: the quote, the exact page version, the checks, both models and the cost.", 8)
    if g.locator("#outBox").is_visible():
        g.locator("#outBox").scroll_into_view_if_needed()
        say("Rejected facts are listed too, each with the check it failed and why.", 7)
    g.evaluate("scrollTo({top: 0, behavior: 'smooth'})")
    g.select_option("#read [name=age]", "9-12")
    g.select_option("#read [name=safety]", "standard")
    fetch("narwahl")
    say("Now a reader fetches from the catalogue. A misspelling still finds the topic, best facts first.", 7)
    fetch("Narwhals")
    say("The same reader asks again with the plural. They get new facts, never the same one twice.", 7)
    fetch("Mercury")
    say("Mercury means several things. The likeliest comes first, and the others are offered.", 7)
    g.click("#facts summary")
    g.wait_for_timeout(800)
    say("Any stored fact can be audited later.", 5)
    g.click("button:text('Pull this fact')")
    g.wait_for_timeout(1000)
    say("A fact that turns out wrong is pulled with a reason. The next fetch, for any reader, no longer has it.", 7)
    fetch("quokka")
    say("A topic we have never seen gets an instant answer, and the pipeline starts in the background.", 7)
    g.wait_for_timeout(22000)
    fetch("quokka")
    say("Half a minute later, the same request has facts.", 7)
    c.close()
    b.close()
