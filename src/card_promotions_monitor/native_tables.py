"""Native HTML table coordinates, including carried row/column spans."""
from html.parser import HTMLParser
from .html_tools import parse_page


class _Rows(HTMLParser):
    def __init__(self, url):
        super().__init__(convert_charrefs=False)
        self.url = url
        self.rows = []
        self.row = None
        self.cell = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.depth += 1
            if self.depth > 1:
                raise ValueError('nested tables require separate scope review')
        if tag == 'tr':
            if self.row is not None:
                raise ValueError('unclosed table row')
            self.row = []
        if tag in {'td', 'th'}:
            if self.row is None or self.cell is not None:
                raise ValueError('invalid table cell boundary')
            attrs = dict(attrs)
            self.cell = {'tag':tag, 'rowspan':int(attrs.get('rowspan','1')), 'colspan':int(attrs.get('colspan','1')), 'parts':[]}
            if not 1 <= self.cell['rowspan'] <= 50 or not 1 <= self.cell['colspan'] <= 50:
                raise ValueError('invalid table span')
        elif self.cell is not None:
            self.cell['parts'].append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag in {'td', 'th'}:
            if self.cell is None:
                raise ValueError('closing absent table cell')
            cell = self.cell
            self.cell = None
            cell['text'] = parse_page(''.join(cell.pop('parts')), self.url).text
            self.row.append(cell)
        elif self.cell is not None:
            self.cell['parts'].append(f'</{tag}>')
        if tag == 'tr':
            if self.row is None or self.cell is not None:
                raise ValueError('invalid row closure')
            self.rows.append(self.row)
            self.row = None
        if tag == 'table':
            self.depth -= 1

    def handle_data(self, text):
        if self.cell is not None:
            self.cell['parts'].append(text)

    def handle_entityref(self, name):
        self.handle_data('&'+name+';')

    def handle_charref(self, name):
        self.handle_data('&#'+name+';')


def table_grid(html, url):
    parser = _Rows(url)
    parser.feed(html)
    if parser.row is not None or parser.cell is not None or parser.depth:
        raise ValueError('incomplete HTML table')
    if len(parser.rows)>200:
        raise ValueError('table row limit exceeded')
    occupied = {}
    for r, row in enumerate(parser.rows):
        col = 0
        for cell in row:
            while (r,col) in occupied:
                col += 1
            cell = {**cell, 'origin':[r,col]}
            for dr in range(cell['rowspan']):
                for dc in range(cell['colspan']):
                    key=(r+dr,col+dc)
                    if key in occupied:
                        raise ValueError('overlapping table spans')
                    occupied[key]=cell
            col += cell['colspan']
    if not occupied:
        return []
    width=max(col for _,col in occupied)+1
    height=max(row for row,_ in occupied)+1
    if height!=len(parser.rows) or width>50:
        raise ValueError('table span exceeds actual rows/columns')
    if any((r,c) not in occupied for r in range(height) for c in range(width)):
        raise ValueError('ragged table grid')
    return [[occupied[(r,c)] for c in range(width)] for r in range(height)]
