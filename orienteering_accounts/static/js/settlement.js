/*
 * Settlement of a race. All amounts are counted on the server: after every change the form is sent there
 * and the table of people is replaced.
 */
document.addEventListener('DOMContentLoaded', function() {
    var form = document.getElementById('settlement-form');
    if (!form) return;

    var costs = document.getElementById('costs');
    var people = document.getElementById('settlement-people');
    var error = document.getElementById('settlement-error');
    var total = form.querySelector('[name="costs-TOTAL_FORMS"]');
    var opened = {};
    var timer, request = 0;

    function crowns(amount) { return amount.toLocaleString('cs-CZ') + '\u00a0Kč'; }

    function field(cost, name) { return cost.querySelector('[name="' + cost.dataset.cost + '-' + name + '"]'); }

    /* Only the fields that make sense for the kind of the cost */
    function showFields(cost) {
        var kind = field(cost, 'kind').value;
        var contribution = field(cost, 'contribution').value;
        cost.querySelectorAll('[data-only-for]').forEach(function(element) { element.hidden = element.dataset.onlyFor !== kind; });
        cost.querySelectorAll('[data-not-for]').forEach(function(element) { element.hidden = element.dataset.notFor === kind; });
        cost.querySelectorAll('[data-only-contribution]').forEach(function(element) {
            element.hidden = kind === 'FOOD' || element.dataset.onlyContribution !== contribution;
        });
    }

    function showSummaries(summaries) {
        costs.querySelectorAll('.cost').forEach(function(cost) {
            var summary = summaries[cost.dataset.cost];
            cost.querySelector('.cost__summary').textContent = summary
                ? (summary.total === undefined ? '' : 'Celkem ' + crowns(summary.total) + '. ') + 'Na osobu ' + (summary.from === summary.to ? crowns(summary.from) : summary.from.toLocaleString('cs-CZ') + ' až ' + crowns(summary.to))
                    + '. Hradí klub ' + crowns(summary.club) + ', členové ' + crowns(summary.member) + '.'
                : 'Zatím se nepočítá: doplň částku a vyber aspoň jednoho člověka.';
        });
    }

    function open(id, isOpen) {
        var button = people.querySelector('[aria-controls="' + id + '"]');
        if (!button) return;
        opened[id] = isOpen;
        button.setAttribute('aria-expanded', isOpen);
        document.getElementById(id).hidden = !isOpen;
    }

    function showPeople(html) {
        var active = document.activeElement;
        var name = people.contains(active) ? active.name : null;
        var control = people.contains(active) ? active.getAttribute('aria-controls') : null;
        people.innerHTML = html;
        Object.keys(opened).forEach(function(id) { if (opened[id]) open(id, true); });
        var focused = name ? people.querySelector('[name="' + name + '"]')
            : control ? people.querySelector('[aria-controls="' + control + '"]') : null;
        if (focused) focused.focus();
    }

    function recount() {
        var current = ++request;
        fetch(form.dataset.previewUrl, {method: 'POST', body: new FormData(form), credentials: 'same-origin'}).then(function(response) {
            if (!response.ok) throw new Error(response.status);
            return response.json();
        }).then(function(data) {
            if (current !== request) return;  // a newer change is on its way
            error.hidden = true;
            showPeople(data.people);
            showSummaries(data.costs);
        }).catch(function() {
            if (current === request) error.hidden = false;
        });
    }

    function recountSoon(delay) {
        request++;  // an answer to the older state must not overwrite what is being typed
        window.clearTimeout(timer);
        timer = window.setTimeout(recount, delay);
    }

    function addCost(kind) {
        var index = Number(total.value);
        var holder = document.createElement('div');
        holder.innerHTML = document.getElementById('cost-template').innerHTML.replace(/__prefix__/g, index);
        var cost = holder.querySelector('.cost');
        costs.appendChild(cost);
        total.value = index + 1;
        field(cost, 'kind').value = kind;
        cost.querySelectorAll('.chips input').forEach(function(input) { input.checked = true; });
        showFields(cost);
        field(cost, 'name').focus();
        recountSoon(0);
    }

    form.addEventListener('click', function(event) {
        var button = event.target.closest('button');
        if (!button) return;
        if (button.dataset.addCost) {
            addCost(button.dataset.addCost);
        } else if (button.classList.contains('cost__remove')) {
            var cost = button.closest('.cost');
            field(cost, 'DELETE').checked = true;
            cost.hidden = true;
            recountSoon(0);
        } else if (button.classList.contains('settlement__name')) {
            var id = button.getAttribute('aria-controls');
            open(id, !opened[id]);
        } else if (button.classList.contains('settlement__reset')) {
            var item = button.closest('.settlement__item');
            item.querySelector('[name^="club__"]').value = item.querySelector('[name^="rule__"]').value;
            recountSoon(0);
        }
    });

    costs.addEventListener('input', function(event) {
        showFields(event.target.closest('.cost'));
        recountSoon(400);
    });
    document.getElementById('id_kind_override').addEventListener('change', function() { recountSoon(0); });
    var rate = document.getElementById('id_exchange_rate');
    if (rate) rate.addEventListener('input', function() { recountSoon(400); });
    people.addEventListener('change', function(event) {
        if (event.target.name && event.target.name.indexOf('club__') === 0) recountSoon(0);
    });
    /* Enter in a field would close the bills */
    form.addEventListener('keydown', function(event) {
        if (event.key === 'Enter' && event.target.tagName === 'INPUT') {
            event.preventDefault();
            event.target.blur();
        }
    });

    costs.querySelectorAll('.cost').forEach(function(cost) {
        showFields(cost);
        cost.hidden = field(cost, 'DELETE').checked;
    });
    showSummaries(JSON.parse(document.getElementById('settlement-summaries').textContent));
});
