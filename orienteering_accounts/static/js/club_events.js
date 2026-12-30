/* Club events: the form of an event, the sign-up and the relay teams. */
(function() {
    /* The number of seats is only for the drivers. */
    function showDependentFields() {
        document.querySelectorAll('[data-shown-for]').forEach(function(field) {
            var select = field.form.elements.transport;
            var wrapper = field.closest('.c-field');
            function update() { wrapper.hidden = select.value !== field.dataset.shownFor; }
            select.addEventListener('change', update);
            update();
        });
    }

    function askBeforeSubmit() {
        document.addEventListener('submit', function(event) {
            var question = event.target.dataset.confirm;
            if (question && !window.confirm(question)) event.preventDefault();
        });
    }

    /* A change of a team is saved right away and only the teams are redrawn. */
    function saveRelays() {
        document.addEventListener('change', function(event) {
            var form = event.target.closest('.js-relays');
            if (!form) return;
            var data = new FormData(form);
            var focused = event.target.id;
            // Another change before the answer would be overwritten by it
            form.querySelectorAll('select, button').forEach(function(element) { element.disabled = true; });
            // Not form.action, that is the buttons named "action"
            fetch(form.getAttribute('action'), {method: 'POST', body: data, credentials: 'same-origin'}).then(function(response) {
                if (!response.ok) throw new Error(response.status);
                return response.text();
            }).then(function(html) {
                var page = new DOMParser().parseFromString(html, 'text/html');
                var section = page.getElementById('relays');
                if (!section) throw new Error('Signed out');
                document.getElementById('relays').replaceWith(document.adoptNode(section));
                var old = document.querySelector('.messages');
                var messages = page.querySelector('.messages');
                if (old) old.remove();
                if (messages) document.getElementById('relays').prepend(document.adoptNode(messages));
                var field = document.getElementById(focused);
                if (field) field.focus();
            }).catch(function() { window.location.reload(); });
        });
    }

    function eventForm() {
        var form = document.querySelector('.club-event-form');
        if (!form) return;
        var defaults = JSON.parse(document.getElementById('question-defaults').textContent);
        var preview = form.querySelector('.js-preview');
        var kind = form.dataset.kind;

        function options(name) { return form.elements['options_' + name]; }

        function update() {
            form.querySelectorAll('[data-for]').forEach(function(part) {
                part.hidden = (part.dataset.for === 'relay') !== (kind === 'relay');
            });
            form.querySelector('[data-fees]').hidden = !form.elements.has_fees.checked;
            preview.textContent = '';
            form.querySelectorAll('[data-question]').forEach(function(row) {
                var name = row.dataset.question;
                var asked = form.elements['ask_' + name].checked;
                row.querySelector('.question__options').hidden = !asked;
                if (!asked) return;
                var paragraph = document.createElement('p');
                var label = document.createElement('strong');
                var text = document.createElement('span');
                label.textContent = row.querySelector('.question__ask').textContent.trim();
                text.className = 'text-muted';
                text.textContent = options(name).value;
                paragraph.append(label, document.createElement('br'), text);
                preview.appendChild(paragraph);
            });
        }

        form.addEventListener('input', update);
        form.addEventListener('change', function(event) {
            if (event.target.name === 'kind') {
                var previous = defaults[kind];
                kind = event.target.value;
                Object.keys(defaults[kind]).forEach(function(name) {
                    form.elements['ask_' + name].checked = defaults[kind][name].asked;
                    // Keeps what the leader wrote
                    if (options(name).value === previous[name].options) options(name).value = defaults[kind][name].options;
                });
            }
            update();
        });
        update();
    }

    document.addEventListener('DOMContentLoaded', function() {
        showDependentFields();
        askBeforeSubmit();
        saveRelays();
        eventForm();
    });
})();
