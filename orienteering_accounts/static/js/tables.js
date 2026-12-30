/*
 * Lists: sorting by any column, search while typing, cards on phones.
 *
 * Works on every table.table-stack, all rows are already in the page.
 *   th[data-no-sort]     column that makes no sense to sort by
 *   td[data-sort]        value to sort by when it differs from the text
 *   tr.pinned            stays at the end, e.g. a total
 *   table[data-no-search]
 *   table[data-static]   only the cards, the page replaces the table itself
 *   .js-search-slot      where the search belongs, otherwise in .filters or above the first table
 */
(function() {
    var MIN_ROWS_FOR_SEARCH = 6;
    var DATE = /^(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})(?:\s(\d{1,2}):(\d{2}))?/;
    var NUMBER = /^[-\u2212]?\d[\d\s]*(?:[.,]\d+)?(?=\s|$)/;
    var collator = new Intl.Collator('cs', {numeric: true, sensitivity: 'base'});

    function create(tag, attributes, text) {
        var element = document.createElement(tag);
        Object.keys(attributes || {}).forEach(function(name) {
            element.setAttribute(name, attributes[name]);
        });
        if (text) element.textContent = text;
        return element;
    }

    function normalize(text) {
        return text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ');
    }

    function setParam(name, value) {
        var url = new URL(window.location);
        if (value) url.searchParams.set(name, value); else url.searchParams.delete(name);
        window.history.replaceState(window.history.state, '', url);
    }

    function cellValue(cell) {
        if (!cell) return '';
        if (cell.dataset.sort !== undefined) return cell.dataset.sort;
        var field = cell.querySelector('input:not([type=hidden]), select, textarea');
        var text = (field ? field.value : cell.textContent).trim();
        return text === '-' ? '' : text;
    }

    function parseDate(text) {
        var match = DATE.exec(text);
        return match && Date.UTC(match[3], match[2] - 1, match[1], match[4] || 0, match[5] || 0);
    }

    function parseNumber(text) {
        var match = NUMBER.exec(text);
        return match && parseFloat(match[0].replace(/\s/g, '').replace('\u2212', '-').replace(',', '.'));
    }

    function Table(table) {
        var self = this;
        this.table = table;
        this.body = table.tBodies[0];
        this.headers = Array.from(table.tHead.rows[0].cells);
        this.labels = this.headers.map(function(th) { return th.textContent.trim(); });
        this.rows = [];
        this.pinned = [];

        // A row travels together with its expandable details
        Array.from(this.body.rows).forEach(function(row) {
            if (row.classList.contains('tx-details-row')) {
                self.rows[self.rows.length - 1].details = row;
            } else if (row.classList.contains('pinned') || row.querySelector('.empty')) {
                self.pinned.push(row);
            } else {
                self.rows.push({row: row});
            }
        });

        this.labelCells();
        if (this.rows.length > 1) this.addSorting();
    }

    Table.prototype.labelCells = function() {
        var labels = this.labels;
        this.rows.map(function(item) { return item.row; }).concat(this.pinned).forEach(function(row) {
            var column = 0;
            var hasTitle = row.querySelector('.card-title');
            Array.from(row.cells).forEach(function(cell, index) {
                var text = cell.textContent.trim();
                if (!hasTitle && index === 0) {
                    cell.classList.add('card-title');
                } else if (labels[column]) {
                    cell.dataset.label = labels[column];
                }
                if ((!text || text === '-') && !cell.querySelector('input:not([type=hidden]), button, i')) {
                    cell.classList.add('is-empty');
                }
                column += cell.colSpan;
            });
        });
    };

    Table.prototype.addSorting = function() {
        var self = this;
        var select = create('select', {'class': 'form-select'});
        select.appendChild(create('option', {value: ''}, 'Výchozí'));

        this.headers.forEach(function(th, column) {
            if (th.hasAttribute('data-no-sort')) return;
            var button = create('button', {type: 'button', 'class': 'sort-button'});
            while (th.firstChild) button.appendChild(th.firstChild);
            th.appendChild(button);
            button.addEventListener('click', function() {
                self.sort(column, th.getAttribute('aria-sort') === 'ascending');
                self.remember();
            });
            select.appendChild(create('option', {value: column + 1}, self.labels[column] + ' \u2191'));
            select.appendChild(create('option', {value: -(column + 1)}, self.labels[column] + ' \u2193'));
        });

        // The header is hidden on phones
        var label = create('label', {'class': 'sort-select'}, 'Řadit podle');
        label.appendChild(select);
        this.table.parentNode.parentNode.insertBefore(label, this.table.parentNode);
        select.addEventListener('change', function() {
            self.restore(Number(select.value));
            self.remember();
        });
        this.select = select;
        this.original = this.rows.slice();
    };

    /* order: column number from 1, negative for descending, 0 for the order from the server */
    Table.prototype.restore = function(order) {
        if (!this.select) return;
        var column = Math.abs(order) - 1;
        if (order && this.headers[column] && !this.headers[column].hasAttribute('data-no-sort')) {
            this.sort(column, order < 0);
        } else {
            this.rows = this.original.slice();
            this.order = 0;
            this.render();
        }
    };

    Table.prototype.sort = function(column, descending) {
        var items = this.rows.map(function(item) {
            return {item: item, text: cellValue(item.row.cells[column])};
        });
        var filled = items.filter(function(entry) { return entry.text !== ''; });
        var parse = [parseDate, parseNumber].find(function(parser) {
            return filled.every(function(entry) { return parser(entry.text) !== null; });
        });
        filled.forEach(function(entry) { entry.value = parse ? parse(entry.text) : entry.text; });
        filled.sort(function(a, b) {
            var result = parse ? a.value - b.value : collator.compare(a.value, b.value);
            return descending ? -result : result;
        });
        // Rows without a value are last in both directions
        this.rows = filled.concat(items.filter(function(entry) { return entry.text === ''; }))
            .map(function(entry) { return entry.item; });
        this.order = descending ? -(column + 1) : column + 1;
        this.render();
    };

    Table.prototype.render = function() {
        var fragment = document.createDocumentFragment();
        this.rows.forEach(function(item) {
            fragment.appendChild(item.row);
            if (item.details) fragment.appendChild(item.details);
        });
        this.pinned.forEach(function(row) { fragment.appendChild(row); });
        this.body.appendChild(fragment);

        var order = this.order;
        this.headers.forEach(function(th, index) {
            if (Math.abs(order) === index + 1) {
                th.setAttribute('aria-sort', order < 0 ? 'descending' : 'ascending');
            } else {
                th.removeAttribute('aria-sort');
            }
        });
        this.select.value = order || '';
    };

    Table.prototype.remember = function() {
        if (tables.length === 1) setParam('sort', this.order);
    };

    /* Without the actions and yes/no columns, otherwise "an" would find every active member. */
    Table.prototype.searchableText = function(item) {
        var headers = this.headers;
        return Array.from(item.row.cells).filter(function(cell, column) {
            var skipped = headers[column] && headers[column].hasAttribute('data-no-sort');
            return !skipped && !/^(Ano|Ne)$/.test(cell.textContent.trim());
        }).concat(item.details || []).map(function(element) { return element.textContent; }).join(' ');
    };

    /* Returns the number of the rows that contain all the words. */
    Table.prototype.search = function(words) {
        var self = this;
        var found = 0;
        this.rows.forEach(function(item) {
            if (item.text === undefined) {
                var text = normalize(self.searchableText(item));
                // "1200" finds "1 200 Kč" too
                item.text = text + ' ' + text.replace(/(\d) (?=\d{3}(?!\d))/g, '$1');
            }
            var matches = words.every(function(word) { return item.text.indexOf(word) !== -1; });
            item.row.hidden = !matches;
            if (item.details) item.details.hidden = !matches;
            if (matches) found++;
        });
        this.pinned.forEach(function(row) { row.hidden = words.length > 0; });
        return found;
    };

    function addSearch(searched) {
        var total = searched.reduce(function(sum, table) { return sum + table.rows.length; }, 0);
        var form = document.querySelector('.filters form');
        if (total < MIN_ROWS_FOR_SEARCH && !form) return;

        var box = create('div', {'class': 'table-search'});
        var label = create('label', {'class': 'form-label', 'for': 'table-search'}, 'Hledat');
        var input = create('input', {
            type: 'search', id: 'table-search', name: 'q', 'class': 'form-control', autocomplete: 'off',
            placeholder: 'Jméno, číslo, částka…'
        });
        var count = create('p', {'class': 'table-count', role: 'status'});
        box.appendChild(label);
        box.appendChild(input);

        var slot = document.querySelector('.js-search-slot');
        var first = searched[0].table.parentNode;
        if (form) {
            form.insertBefore(box, form.firstChild);
            form.parentNode.insertAdjacentElement('afterend', count);
        } else if (slot) {
            slot.appendChild(box);
            slot.appendChild(count);
        } else {
            var anchor = first.previousElementSibling && first.previousElementSibling.matches('.sort-select, h2')
                ? first.previousElementSibling : first;
            if (anchor.previousElementSibling && anchor.previousElementSibling.matches('h2')) anchor = anchor.previousElementSibling;
            anchor.parentNode.insertBefore(box, anchor);
            anchor.parentNode.insertBefore(count, anchor);
        }

        function search() {
            var words = normalize(input.value).split(' ').filter(Boolean);
            var found = searched.reduce(function(sum, table) { return sum + table.search(words); }, 0);
            count.textContent = !words.length ? 'Celkem ' + total
                : found ? 'Nalezeno ' + found + ' z ' + total : 'Nic nenalezeno';
        }

        input.addEventListener('input', function() {
            search();
            setParam('q', input.value.trim());
        });
        input.addEventListener('keydown', function(event) {
            if (event.key === 'Enter') event.preventDefault();
        });
        input.value = new URLSearchParams(window.location.search).get('q') || '';
        search();
    }

    /* Filters are applied right after a change, there is no button. */
    function submitFiltersOnChange() {
        document.querySelectorAll('.filters form').forEach(function(form) {
            var timer;
            function submit() {
                var sort = new URLSearchParams(window.location.search).get('sort');
                if (sort) form.appendChild(create('input', {type: 'hidden', name: 'sort', value: sort}));
                form.submit();
            }
            form.addEventListener('change', function(event) {
                window.clearTimeout(timer);
                if (event.target.matches('select')) {
                    submit();
                } else if (event.target.matches('[type=date]')) {
                    // A year typed on the keyboard is a valid date from its first digit
                    var year = event.target.value.slice(0, 4);
                    if (!event.target.value || year >= '2000') timer = window.setTimeout(submit, 700);
                }
            });
        });
    }

    var tables = [];

    document.addEventListener('DOMContentLoaded', function() {
        tables = Array.from(document.querySelectorAll('table.table-stack:not([data-static])')).map(function(table) {
            return new Table(table);
        });

        if (tables.length === 1) {
            var order = Number(new URLSearchParams(window.location.search).get('sort'));
            if (order) tables[0].restore(order);
        }

        var searched = tables.filter(function(table) { return !table.table.hasAttribute('data-no-search'); });
        if (searched.length) addSearch(searched);
        submitFiltersOnChange();
    });
})();
