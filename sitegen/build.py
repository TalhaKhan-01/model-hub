"""Build the project site: sitegen/pages/*.html + layout.html -> site/<path>/index.html, sitemap.xml.

Run: python3 -I sitegen/build.py   (stdlib only; site/ stays plain static files, Vercel serves it as is)
Then checks every internal link and #anchor, and exits 1 if one is broken.
"""
import html
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "..", "site")
REPO = "https://github.com/TalhaKhan-01/model-hub"  # public repository: every GitHub link and the install command
URL = "https://model-hub-psi.vercel.app"           # production address, for canonical links and the sitemap
NAV = [("/features/", "Features"), ("/how-it-works/", "How it works"), ("/install/", "Install"),
       ("/security/", "Security"), ("/changelog/", "Changelog")]


def version():
    with open(os.path.join(HERE, "..", "server.py")) as f:
        return re.search(r'^VERSION = "([^"]+)"', f.read(), re.M).group(1)


def page(name):
    with open(os.path.join(HERE, "pages", name)) as f:
        src = f.read()
    m = re.match(r"<!--\n(.*?)\n-->\n", src, re.S)
    meta = dict(line.split(": ", 1) for line in m.group(1).splitlines())
    return meta, src[m.end():]


def out_path(path):
    return os.path.join(SITE, path.strip("/"), "index.html") if path != "/" else os.path.join(SITE, "index.html")


def build():
    with open(os.path.join(HERE, "layout.html")) as f:
        layout = f.read()
    ver, built = version(), []
    for name in sorted(os.listdir(os.path.join(HERE, "pages"))):
        meta, body = page(name)
        nav = "".join(f'<a href="{p}"{" aria-current=page" if p == meta["path"] else ""}>{label}</a>' for p, label in NAV)
        vals = {"title": html.escape(meta["title"]), "description": html.escape(meta["description"]), "path": meta["path"],
                "page": name[:-5], "nav": nav, "body": body.replace("{{repo}}", REPO).replace("{{version}}", ver),
                "repo": REPO, "site": URL, "version": ver}
        doc = re.sub(r"\{\{(\w+)\}\}", lambda m: vals[m.group(1)], layout)
        dst = out_path(meta["path"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w") as f:
            f.write(doc)
        built.append(meta["path"])
    with open(os.path.join(SITE, "sitemap.xml"), "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "".join(f"  <url><loc>{URL}{p}</loc></url>\n" for p in built) + "</urlset>\n")
    return built


def check(built):
    """Every href="/..." must be a built page or a file in site/, and every #anchor must exist there."""
    ids, bad = {}, []
    for p in built:
        with open(out_path(p)) as f:
            ids[p] = set(re.findall(r'\sid="([^"]+)"', f.read()))
    for p in built:
        with open(out_path(p)) as f:
            text = f.read()
        for href in re.findall(r'href="([^"]+)"', text):
            if href.startswith("#"):
                target, frag = p, href[1:]
            elif href.startswith("/"):
                target, _, frag = href.partition("#")
            else:
                continue
            if target in ids:
                if frag and frag not in ids[target]:
                    bad.append(f"{p}: {href} (no id {frag})")
            elif not os.path.isfile(os.path.join(SITE, target.lstrip("/"))):
                bad.append(f"{p}: {href}")
    return bad


if __name__ == "__main__":
    pages = build()
    broken = check(pages)
    print(f"built {len(pages)} pages: {' '.join(pages)}")
    for b in broken:
        print("broken link:", b)
    sys.exit(1 if broken else 0)
