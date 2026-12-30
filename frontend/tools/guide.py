"""Render the static Guide shell from one catalogue. Article bodies remain editable HTML."""

import argparse
import json
import re
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1] / 'public/guide'
START = 'intro/index'
# (menu title, section id, ordered articles). An article belongs to one chapter only.
CHAPTERS = [
    (
        '日常使用',
        'daily',
        {
            'intro/quick-start': '第一次对话与附件',
            'guide/assistant-conversations': '使用智能助手',
            'guide/workspace-agent': '工作空间与文件成果',
            'guide/workbench': '工作台与个人用量',
        },
    ),
    (
        '配置团队资源',
        'resources',
        {
            'intro/models': '接入与验证模型',
            'intro/knowledge': '搭建与维护知识库',
            'guide/agent-configuration': '创建与发布智能助手',
            'guide/skills': '安装与发布技能',
            'guide/mcp': '接入与维护 MCP 服务',
        },
    ),
    (
        '开发接入',
        'developer',
        {
            'developers/index': '创建应用与授权',
            'developers/model-api': '调用模型',
            'developers/agent-api': '调用智能体',
            'developers/resources': '调用资源 API',
            'developers/mcp': '发布与调用 MCP 工具',
            'developers/application-governance': '监控、限流与密钥轮换',
        },
    ),
    (
        '平台管理',
        'admin',
        {
            'operations/module-permissions': '用户、部门与角色',
            'operations/credits': '用量与积分管理',
            'operations/admin-console': '应用治理、存储与审计',
        },
    ),
    (
        '部署运维',
        'ops',
        {
            'operations/deployment': '安装、升级与恢复',
            'operations/lan-access': '局域网与 HTTPS',
            'operations/workspace-sandbox': '工作空间执行环境',
        },
    ),
    (
        '技术参考',
        'reference',
        {
            'mechanisms/index': '架构、执行与超时',
            'mechanisms/memory': '会话记忆与摘要',
            'mechanisms/file-boundaries': '知识、文件与执行隔离',
            'developers/model-inference': '模型接口参考',
            'developers/model-provider-usage': '厂商计量与结算归属',
            'operations/development': '源码开发与验证',
            'versions/index': '版本记录',
        },
    ),
]
HOME_TITLE = '平台使用指南'
DOCUMENT_VERSION = '1.1.0'
TITLES = {START: HOME_TITLE, **{p: t for _, _, pages in CHAPTERS for p, t in pages.items()}}
PRIMARY = [
    ('使用指南', START, ('start', 'daily', 'resources')),
    ('开发接入', 'developers/index', ('developer',)),
    ('管理与运维', 'operations/module-permissions', ('admin', 'ops')),
    ('技术参考', 'mechanisms/index', ('reference',)),
]
# Keep old URLs, including deep links to moved sections. No redirect target comes from the URL.
ALIASES = {
    'intro/scenarios': (
        START,
        {
            '行政与财务制度查询': 'guide/assistant-conversations',
            '批量处理团队资料': 'guide/workspace-agent',
            '在业务系统里调用模型和助手': 'developers/index',
        },
    ),
    'guide/usage': (
        START,
        {
            '提问和整理资料': START + '#daily',
            '给团队准备资源': START + '#resources',
            '应用开发': START + '#developer',
            '查看使用情况': 'guide/workbench',
        },
    ),
    'guide/model-trials': ('intro/models#verify', {'发起试用': 'intro/models#verify'}),
    'guide/assistant-attachments': ('guide/assistant-conversations#添加附件', {}),
    'guide/knowledge-sharing': (
        'intro/knowledge#kb-share',
        {'邀请成员': 'intro/knowledge#kb-share', '分配维护工作': 'intro/knowledge#share'},
    ),
    'guide/knowledge-retrieval': (
        'intro/knowledge#kb-query',
        {
            '验证检索': 'intro/knowledge#kb-query',
            '调整助手引用内容': 'guide/agent-configuration#agent-knowledge',
        },
    ),
    'developers/developer-keys': ('developers/index#创建访问密钥', {}),
    'developers/resources-v1': ('developers/resources', {}),
    'mechanisms/architecture': ('mechanisms/index#flow', {}),
    'mechanisms/runtime': ('mechanisms/index#admission', {}),
    'mechanisms/execution-admission': (
        'mechanisms/index#职责与事务',
        {
            '身份与来源': 'developers/model-provider-usage#身份与来源',
            '估算与收费': 'developers/model-provider-usage#估算与收费',
        },
    ),
    'mechanisms/knowledge': ('mechanisms/file-boundaries#indexing', {}),
    'mechanisms/document-parsing': (
        'intro/knowledge#kb-upload',
        {
            '上传后怎么验证': 'intro/knowledge#kb-query',
            '文档处理失败时': 'intro/knowledge#kb-parse',
        },
    ),
    'mechanisms/workspace': ('mechanisms/file-boundaries#sandbox', {}),
    'mechanisms/context-memory': ('mechanisms/memory#summary', {}),
    'mechanisms/permissions': (
        'operations/module-permissions#给角色开放功能',
        {
            'roles': 'operations/module-permissions#给角色开放功能',
            'sources': 'operations/module-permissions#常用授权场景',
            'keys': 'developers/index#credentials',
            'usage': 'operations/credits#查看用量',
        },
    ),
    'mechanisms/model-timeouts': ('mechanisms/index#timing', {}),
    'mechanisms/billing': ('operations/credits#查看用量', {}),
    'versions/1.0.0': ('versions/index#100--当前文档版本', {}),
}


def href(key):
    page, mark, anchor = key.partition('#')
    return '../' + page + '.html' + mark + anchor


def group_for(key):
    return next((chapter for chapter in CHAPTERS if key in chapter[2]), ('开始使用', 'start', {START: HOME_TITLE}))


def primary(group, prefix='../'):
    return '\n'.join(
        f'        <a href="{prefix}{key}.html"' + (' aria-current="true"' if group in groups else '') + f'>{title}</a>'
        for title, key, groups in PRIMARY
    )


def sidebar(key):
    def item(page):
        selected = ' aria-current="page"' if page == key else ''
        return f'<a href="{href(page)}"{selected}>{TITLES[page]}</a>'

    output = [item(START)]
    for name, slug, pages in CHAPTERS:
        state = ' open' if key in pages or (key == START and slug == 'daily') else ''
        output.append(f'<details class="nav-group"{state}><summary>{name}</summary>')
        output.extend('  ' + item(page) for page in pages)
        output.append('</details>')
    return '\n          '.join(output)


def pageturn(key, group):
    if key == START:
        return ''
    _, slug, pages = group
    keys = list(pages)
    i = keys.index(key)
    targets = [
        ('prev', keys[i - 1], '← ' + pages[keys[i - 1]]) if i else ('home', START + '#' + slug, '← 任务导航'),
        ('next', keys[i + 1], pages[keys[i + 1]] + ' →') if i + 1 < len(keys) else ('home', START, '返回任务导航 ↑'),
    ]
    links = '\n'.join(f'        <a rel="{rel}" href="{href(dest)}">{label}</a>' for rel, dest, label in targets)
    return f'      <nav class="page-nav" aria-label="本章翻页">\n{links}\n      </nav>\n'


def body_of(html):
    main = html.split('<main', 1)[1].split('</main>', 1)[0]
    start = re.search(r'<div class="tour-heading"|<h1[ >]', main)
    if not start:
        raise ValueError('Missing article title')
    body = main[start.start() :].partition('<nav class="page-nav"')[0].rstrip()
    return body


def toc_links(key, body):
    if key == START:
        return [(slug, name) for name, slug, _ in CHAPTERS]
    # A tutorial may have several steps followed by ordinary sections.
    items = []
    for m in re.finditer(
        r'(?:<section\b[^>]*?\bid="([^"]+)"[^>]*>\s*)?<h([23])(?: id="([^"]+)")?[^>]*>(.*?)</h\2>', body, re.S
    ):
        anchor = m[3] or m[1]
        if not anchor or (m[2] == '3' and 'class="tour-step"' not in m[0]):
            continue
        label = unescape(re.sub('<[^>]+>', '', m[4])).strip()
        if label:
            items.append((anchor, label))
    return items


def render(key, body):
    group = group_for(key)
    title = TITLES[key]
    body = re.sub(r'<h1[^>]*>.*?</h1>', '<h1>' + title + '</h1>', body, count=1, flags=re.S)
    marked = 'class="tour' in body or key == START
    extra = '<link rel="stylesheet" href="../assets/tutorial.css">' if marked else ''
    script = '  <script src="../assets/tutorial.js" defer></script>\n' if marked and key != START else ''
    links = '\n'.join(f'        <a href="#{escape(a)}">{escape(t)}</a>' for a, t in toc_links(key, body))
    label = '选择任务' if key == START else '本页目录'
    home = f'<a href="{href(START)}">使用指南</a>' if key != START else '使用指南'
    place = (
        '' if key == START else f'<span aria-hidden="true">/</span><a href="{href(START)}#{group[1]}">{group[0]}</a>'
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} · DAIP</title>
  <link rel="stylesheet" href="../mechanisms/style.css">
  {extra}
  <link rel="icon" href="../assets/daip-symbol.png">
</head>
<body>
  <header>
    <div class="bar">
      <a href="../intro/index.html" aria-label="使用指南首页"><img class="logo" src="../assets/daip-wordmark.png" alt="DAIP" width="1200" height="360"></a>
      <nav aria-label="主导航">
{primary(group[1])}
      </nav>
      <a class="platform-shortcut" href="/" target="_blank" rel="noopener noreferrer">进入平台</a>
    </div>
  </header>
  <div class="layout">
    <aside class="sidebar">
      <details class="doc-menu" open>
        <summary>文档目录</summary>
        <nav aria-label="文档目录">
          {sidebar(key)}
        </nav>
      </details>
    </aside>
    <main class="docs-article{' walkthrough' if marked else ''}">
      <div class="breadcrumb">{home}{place}<a class="docs-version" href="../versions/index.html">文档版本 {DOCUMENT_VERSION}</a></div>
      {body}
{pageturn(key, group)}    </main>
    <aside class="toc">
      <nav aria-label="本页目录">
        <strong>{label}</strong>
{links}
      </nav>
    </aside>
  </div>
  <script src="../assets/docs-nav.js" defer></script>
{script}</body>
</html>
""".replace('  \n  <link rel="icon"', '  <link rel="icon"')


# The previous guide allowed heuristic caching. Use a fresh URL for the new
# layout on the first visit. After that Nginx revalidates with ETag.
EDITION = '2'


def current_links(content):
    return re.sub(
        r'((?:href|src|data-finish)="[a-zA-Z0-9_./-]+\.(?:html|css|js))(?:\?v=\d+)?(?=["#])',
        lambda match: match[1] + '?v=' + EDITION,
        content,
    )


def redirect(targets, bodies):
    target, custom = targets
    base = target.split('#')[0]
    fragments = {i: href(base + '#' + i) for i in re.findall(r' id="([^"]+)"', bodies[base])}
    fragments.update({i: href(v) for i, v in custom.items()})
    mapping = escape(
        json.dumps(
            {k: v.replace('.html', '.html?v=' + EDITION) for k, v in fragments.items()},
            ensure_ascii=False,
            separators=(',', ':'),
        )
    )
    link = href(target).replace('.html', '.html?v=' + EDITION)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{TITLES[base]} · DAIP</title>
  <noscript><meta http-equiv="refresh" content="0; url={link}"></noscript>
</head>
<body>
  <p>文档已合并到<a id="destination" href="{link}" data-sections="{mapping}">{TITLES[base]}</a>。</p>
  <script src="../assets/guide-redirect.js"></script>
</body>
</html>
"""


# A step count is read from the actual screenshot tutorial, not maintained separately.
EXAMPLES = {
    'intro/quick-start': '拖入周会记录，整理待办表',
    'guide/assistant-conversations': '问差旅报销制度，核对来源',
    'guide/workspace-agent': '比较月报，回看步骤并下载清单',
    'intro/models': '从凭据到成员实际调用',
    'intro/knowledge': '上传制度，验证检索与共享',
    'guide/agent-configuration': '搭建报销助手，调试后按需开放',
    'developers/index': '为业务系统配置一把访问密钥',
}


def landing(bodies):
    result = [
        '<div class="tour-heading"><h1>'
        + HOME_TITLE
        + '</h1><a class="product-link" href="../index.html">产品介绍 →</a></div>',
        '<p class="lead" id="roles">选择你想完成的任务，跟着截图操作。带示例的教程可以下载资料，边做边核对结果。</p>',
        '<div class="start-links" id="first"><a href="quick-start.html">开始第一次对话 →</a><a href="../operations/deployment.html">首次部署</a></div>',
        '<div id="directory">',
    ]
    for name, slug, pages in CHAPTERS:
        result.append(f'<section class="chapter" id="{slug}"><h2>{name}</h2>')
        examples = [p for p in pages if p in EXAMPLES]
        if examples:
            result.append('<div class="tour-directory">')
            for p in examples:
                count = bodies[p].count('class="tour-step"')
                result.append(
                    f'  <a href="{href(p)}"><strong>{pages[p]}</strong><span>{EXAMPLES[p]}</span><b>{count} 步 →</b></a>'
                )
            result.append('</div>')
        more = [f'<a href="{href(p)}">{t}</a>' for p, t in pages.items() if p not in EXAMPLES]
        result.append('<div class="chapter-links">' + ''.join(more) + '</div></section>')
    result += [
        '</div>',
        '<details class="tour-detail" id="capabilities"><summary>DAIP 能做什么？</summary><p>你可以用对话整理会议记录，让智能助手查找团队制度，或在工作空间核对报表、确认处理方案并下载结果。开发人员还可以通过 API 接入业务系统。菜单和可用资源取决于账号授权。</p></details>',
        '<p id="sources" class="tour-note">截图使用演示数据，实际界面会根据账号权限显示可用功能。</p>',
    ]
    return ('\n      ').join(result)


class PageLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.anchors = set()
        self.links = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if 'id' in attr:
            anchor = attr['id']
            if anchor in self.anchors:
                raise ValueError(f'Duplicate anchor: {anchor}')
            self.anchors.add(anchor)
        for name in ('href', 'src', 'data-finish'):
            if attr.get(name):
                self.links.append(attr[name])
        if 'data-sections' in attr:
            self.links.extend(json.loads(attr['data-sections']).values())


def validate(output):
    pages = {name: PageLinks(content) for name, content in output.items()}
    problems = []
    for name, page in pages.items():
        for link in page.links:
            url = urlsplit(link)
            if url.scheme or url.netloc or link == '/' or link.startswith('downloads/'):
                continue
            src = ROOT / name
            target = (src.parent / unquote(url.path)).resolve() if url.path else src
            if target.is_dir():
                target = target / 'index.html'
            dest = target.relative_to(ROOT).as_posix()
            if dest.endswith('.html'):
                if dest not in pages or dest[:-5] in ALIASES:
                    problems.append(f'{name}: use a current page for {link}')
                elif url.fragment and unquote(url.fragment) not in pages[dest].anchors:
                    problems.append(f'{name}: missing anchor {link}')
            elif not target.is_file():
                problems.append(f'{name}: missing file {link}')
    for path in ROOT.glob('*/*.html'):
        if path.relative_to(ROOT).as_posix() not in output and path.parent.name not in ('downloads', 'assets'):
            problems.append(f'Unlisted article: {path.name}')
    if problems:
        raise SystemExit('\n'.join(problems))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Report out-of-date static pages without changing them')
    args = parser.parse_args()
    bodies = {k: body_of((ROOT / (k + '.html')).read_text(encoding='utf-8')) for k in TITLES if k != START}
    bodies[START] = landing(bodies)
    output = {k + '.html': render(k, body) for k, body in bodies.items()}
    output.update({k + '.html': redirect(v, bodies) for k, v in ALIASES.items()})
    home = (ROOT / 'index.html').read_text(encoding='utf-8')
    output['index.html'] = re.sub(
        r'(<nav class="header-nav" aria-label="主导航">).*?</nav>',
        lambda m: m[1] + '\n' + primary('', prefix='') + '\n      </nav>',
        home,
        count=1,
        flags=re.S,
    )
    output['index.html'] = re.sub(
        r'>文档版本 [0-9.]+</a>', f'>文档版本 {DOCUMENT_VERSION}</a>', output['index.html'], count=1
    )
    output = {name: current_links(text) for name, text in output.items()}
    validate(output)
    changed = []
    for name, content in output.items():
        path = ROOT / name
        if not path.exists() or path.read_text(encoding='utf-8') != content:
            changed.append(name)
            if not args.check:
                path.write_text(content, encoding='utf-8')
    if changed and args.check:
        raise SystemExit('Regenerate Guide navigation: ' + ', '.join(changed))
    print(f'{len(TITLES)} topics, {len(ALIASES)} redirects, {len(changed)} changed')


if __name__ == '__main__':
    main()
