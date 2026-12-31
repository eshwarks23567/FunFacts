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

    def say(text, seconds=5):
        g.evaluate(CAPTION, text)
        g.wait_for_timeout(seconds * 1000)

    def tell(topic):
        g.fill("#readForm [name=topic]", topic)
        g.click("#readForm .go")
        g.wait_for_timeout(1000)

    g.goto(url)
    say("A topic goes in. Only facts that a source proves come out, for readers aged 6 to 12.", 6)
    g.wait_for_selector("#example:not([hidden])")
    g.evaluate("document.querySelector('#example').scrollIntoView({behavior: 'smooth', block: 'center'})")
    say("The home page has a fun fact of the day, the same for everyone, with its proof.", 6)
    g.evaluate("scrollTo({top: 0, behavior: 'smooth'})")
    g.type(".big", "crocodile", delay=130)
    g.click("#makeForm .go")
    say("A live run: find the Wikipedia page, write facts with quotes, check them in code, then have a second model judge them.", 1)
    g.wait_for_function("!document.querySelector('#bench').hidden", timeout=150000)
    g.evaluate("document.querySelector('#bench').scrollIntoView({behavior: 'smooth'})")
    say("Each fact sits beside its source, with the words that prove it marked. The whole run's cost is shown too.", 8)
    g.locator("#kept .fact").nth(2).click()
    say("Every kept fact can be checked this way: source version, checks, both models and cost.", 7)
    where = ""
    if not g.locator("#away").is_visible():  # nothing was rejected this time, so show a saved run that has rejects
        where = " This is the saved run for Mercury."
        g.evaluate("scrollTo({top: 0, behavior: 'smooth'})")
        g.wait_for_timeout(700)
        g.click("#makeCards .card >> nth=2")
        g.wait_for_selector("#away", timeout=20000)
    g.evaluate("document.querySelector('#away').scrollIntoView({behavior: 'smooth', block: 'center'})")
    say("Facts that failed are listed with the reason." + where, 7)
    g.evaluate("location.hash = '#read'")
    g.select_option("#readForm [name=age]", "9-12")
    g.click(".grown summary")
    g.select_option("#readForm [name=safety]", "standard")
    g.click(".grown summary")
    tell("crocodle")
    say("A reader fetches from the catalogue. The name is misspelt, and still finds the topic, best fact first.", 7)
    for _ in range(2):
        g.click("#next")
        g.wait_for_timeout(2500)
    say("Another fact each time, never the same one twice for this reader.", 6)
    tell("Mercury")
    g.evaluate("document.querySelector('#note').scrollIntoView({behavior: 'smooth', block: 'center'})")
    say("Mercury means several things. The likeliest comes first, and the others are offered.", 7)
    g.click("#howBtn")
    g.wait_for_timeout(700)
    g.evaluate("document.querySelector('#how').scrollIntoView({behavior: 'smooth', block: 'center'})")
    say("Any stored fact can be audited later.", 6)
    g.click("#wrongBtn")
    g.type("[name=reason]", "Showing how a fact is withdrawn", delay=40)
    g.fill("#pullForm [name=token]", token)
    say("If a fact turns out to be wrong, it is pulled with a reason.", 4)
    g.click("#pullForm .go")
    g.wait_for_timeout(700)
    g.evaluate("scrollTo({top: 0, behavior: 'smooth'})")
    say("It is gone from the next fetch, for every reader.", 5)
    tell("hummingbird")
    say("A topic we have never seen gets an instant answer, and the pipeline starts in the background.", 3)
    g.wait_for_selector("#one:not(.quiet)", timeout=40000)
    say("A few seconds later the checked facts are stored, and the page shows one by itself.", 7)
    g.click("text=Send a fact")
    say("Readers can send in their own fact, with the Wikipedia page and the sentence that proves it.", 3)
    g.fill("[name=source]", "https://en.wikipedia.org/wiki/Sloth")
    for fact, quote, text in (
            ("Sloths can run faster than a horse.", "Sloths are almost helpless on the ground but are able to swim.", "The sentence is real but does not prove the claim, so it is refused."),
            ("Tiny green algae grow in a sloth's fur and help it hide in the trees.", "The shaggy coat has grooved hair that is host to symbiotic green algae which camouflage sloths in the trees and provide it nutrients.", "This one is proven. It still waits for an adult before other children see it.")):
        g.fill("[name=fact]", fact)
        g.fill("[name=quote]", quote)
        g.wait_for_timeout(1500)
        g.click("#shareForm .go")
        g.wait_for_function("!document.querySelector('#shareForm .go').disabled", timeout=60000)
        g.evaluate("document.querySelector('#shareSays').scrollIntoView({behavior: 'smooth', block: 'center'})")
        say(text, 6)
    if not g.is_visible("#shareProof"):
        raise SystemExit("the good fact was refused, so the last captions would be untrue: " + g.inner_text("#shareSays"))
    g.click(".staff summary")
    g.fill("#staffForm [name=token]", token)
    g.click("#staffForm .go")
    g.wait_for_selector("#queue .go")
    g.evaluate("document.querySelector('#queue').scrollIntoView({behavior: 'smooth', block: 'center'})")
    say("An adult sees the fact beside its proof, and approves it or turns it down.", 5)
    g.locator("#queue .go").last.click()
    g.wait_for_timeout(1200)
    g.evaluate("document.querySelector('#staffSays').scrollIntoView({behavior: 'smooth', block: 'center'})")
    say("Approved facts join the catalogue, with their evidence.", 5)
    c.close()
    b.close()
