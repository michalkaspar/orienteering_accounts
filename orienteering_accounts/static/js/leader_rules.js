/* Rules for the leaders of races: adding, removing and moving. The position is the order on the page. */
document.addEventListener('DOMContentLoaded', function() {
    var form = document.getElementById('leader-rules');
    if (!form) return;

    var rules = document.getElementById('rules');
    var total = form.querySelector('[name="form-TOTAL_FORMS"]');

    function visible() { return Array.from(rules.children).filter(function(rule) { return !rule.hidden; }); }

    function refresh() {
        Array.from(rules.children).forEach(function(rule, index) {
            rule.querySelector('[name$="-position"]').value = index + 1;
        });
        visible().forEach(function(rule, index, all) {
            rule.querySelector('[data-move="up"]').disabled = index === 0;
            rule.querySelector('[data-move="down"]').disabled = index === all.length - 1;
        });
    }

    document.getElementById('add-rule').addEventListener('click', function() {
        var html = document.getElementById('rule-template').innerHTML.replace(/__prefix__/g, total.value);
        rules.insertAdjacentHTML('afterbegin', html);
        total.value = Number(total.value) + 1;
        refresh();
        rules.firstElementChild.querySelector('select').focus();
    });

    rules.addEventListener('click', function(event) {
        var button = event.target.closest('button');
        if (!button) return;
        var rule = button.closest('[data-rule]');
        var all = visible();
        var index = all.indexOf(rule);

        if (button.hasAttribute('data-remove')) {
            rule.querySelector('[name$="-DELETE"]').checked = true;
            rule.hidden = true;
        } else if (button.dataset.move === 'up') {
            rules.insertBefore(rule, all[index - 1]);
        } else {
            rules.insertBefore(all[index + 1], rule);
        }
        refresh();
    });

    refresh();
});
