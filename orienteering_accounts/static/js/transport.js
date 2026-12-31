/* Transport to a race or to an event of the club: keeps the choices of the people, the crews and the free seats together. */
document.addEventListener('DOMContentLoaded', function() {
    var form = document.getElementById('transport-form');
    if (!form) return;

    var vehicles = document.getElementById('vehicles');
    var total = form.querySelector('[name="vehicles-TOTAL_FORMS"]');
    var rides = Array.from(form.querySelectorAll('.js-ride'));

    function field(vehicle, name) { return vehicle.querySelector('[name="' + vehicle.dataset.vehicle + '-' + name + '"]'); }

    function activeVehicles() { return Array.from(vehicles.querySelectorAll('.vehicle')).filter(function(vehicle) { return !field(vehicle, 'DELETE').checked; }); }

    function guests(vehicle) { return field(vehicle, 'guests').value.split(',').map(function(name) { return name.trim(); }).filter(Boolean); }

    function name(vehicle) { return field(vehicle, 'name').value.trim() || 'Vozidlo bez názvu'; }

    /* The driver first, the same as in the e-mail */
    function crew(vehicle) {
        var driver = field(vehicle, 'driver').value;
        return rides.filter(function(ride) { return ride.value === vehicle.dataset.vehicle; }).sort(function(a, b) {
            return (b.dataset.person === driver) - (a.dataset.person === driver);
        });
    }

    function free(vehicle) { return Number(field(vehicle, 'seats').value) - crew(vehicle).length - guests(vehicle).length; }

    function plural(count, one, few, many) { return count + '\u00a0' + (count === 1 ? one : count > 1 && count < 5 ? few : many); }

    function update() {
        var active = activeVehicles();
        rides.forEach(function(ride) {
            active.forEach(function(vehicle) {
                var option = ride.querySelector('option[value="' + vehicle.dataset.vehicle + '"]');
                if (!option) {
                    option = document.createElement('option');
                    option.value = vehicle.dataset.vehicle;
                    ride.appendChild(option);
                }
                option.textContent = name(vehicle);
            });
            Array.from(ride.options).forEach(function(option) {
                if (option.value.indexOf('vehicles-') === 0 && !active.some(function(vehicle) { return vehicle.dataset.vehicle === option.value; })) option.remove();
            });
        });
        active.forEach(function(vehicle) {
            var people = crew(vehicle).map(function(ride) { return ride.dataset.name; }).concat(guests(vehicle));
            var seats = free(vehicle);
            var summary = vehicle.querySelector('.vehicle__crew');
            summary.textContent = (people.length ? people.join(', ') + '. ' : 'Zatím nikdo. ')
                + (seats < 0 ? 'Chybí ' + plural(-seats, 'místo', 'místa', 'míst') + '!' : 'Volno: ' + seats + '.');
            summary.classList.toggle('u-color-danger', seats < 0);
        });
        var waiting = rides.filter(function(ride) { return !ride.value; });
        var wanting = waiting.filter(function(ride) { return 'wants' in ride.dataset; });
        var seats = active.reduce(function(sum, vehicle) { return sum + Math.max(free(vehicle), 0); }, 0);
        document.getElementById('transport-status').textContent = waiting.length
            ? 'Nerozdělených: ' + waiting.length + ', z toho dopravu chce ' + wanting.length + '. Volných míst: ' + seats + '.'
            : 'Všichni jsou rozdělení. Volných míst: ' + seats + '.';
        document.getElementById('transport-fill').disabled = !wanting.length || !seats;
    }

    function ride(person) { return rides.find(function(ride) { return ride.dataset.person === person; }); }

    /* A person drives at most one vehicle and sits in it */
    function driverChanged(vehicle) {
        var driver = field(vehicle, 'driver').value;
        if (!driver) return;
        activeVehicles().forEach(function(other) {
            if (other !== vehicle && field(other, 'driver').value === driver) field(other, 'driver').value = '';
        });
        ride(driver).value = vehicle.dataset.vehicle;
    }

    function rideChanged(ride) {
        activeVehicles().forEach(function(vehicle) {
            if (field(vehicle, 'driver').value === ride.dataset.person && ride.value !== vehicle.dataset.vehicle) field(vehicle, 'driver').value = '';
        });
    }

    function addVehicle(kind, label, seats) {
        var holder = document.createElement('div');
        holder.innerHTML = document.getElementById('vehicle-template').innerHTML.replace(/__prefix__/g, total.value);
        var vehicle = holder.querySelector('.vehicle');
        vehicles.appendChild(vehicle);
        total.value = Number(total.value) + 1;
        vehicle.dataset.kind = field(vehicle, 'kind').value = kind;
        /* Only one bus usually goes */
        var same = activeVehicles().filter(function(other) { return other.dataset.kind === kind; }).length;
        field(vehicle, 'name').value = same > 1 ? label + ' ' + same : label;
        field(vehicle, 'seats').value = seats;
        update();
        field(vehicle, 'name').select();
    }

    /* Families first, the biggest ones before the smaller ones, always to the vehicle with the most free seats */
    function fill() {
        var families = {};
        rides.forEach(function(ride) {
            if (ride.value || !('wants' in ride.dataset)) return;
            (families[ride.dataset.family] = families[ride.dataset.family] || []).push(ride);
        });
        function emptiest() { return activeVehicles().sort(function(a, b) { return free(b) - free(a); })[0]; }
        Object.values(families).sort(function(a, b) { return b.length - a.length; }).forEach(function(family) {
            /* Someone of the family may already sit somewhere */
            var home = activeVehicles().find(function(vehicle) {
                return free(vehicle) >= family.length && crew(vehicle).some(function(ride) { return ride.dataset.family === family[0].dataset.family; });
            });
            var vehicle = home || emptiest();
            if (free(vehicle) >= family.length) {
                family.forEach(function(ride) { ride.value = vehicle.dataset.vehicle; });
            } else {
                family.forEach(function(ride) {
                    var next = emptiest();
                    if (free(next) > 0) ride.value = next.dataset.vehicle;
                });
            }
        });
        update();
    }

    function overview() {
        return activeVehicles().map(function(vehicle) {
            var departure = field(vehicle, 'departure').value.trim();
            var driver = field(vehicle, 'driver').value;
            var people = crew(vehicle).map(function(ride) {
                return ride.dataset.name + (ride.dataset.person === driver ? ' (řidič)' : '');
            }).concat(guests(vehicle));
            return '*' + name(vehicle) + '*' + (departure ? '\nOdjezd: ' + departure : '') + '\n' + people.join(', ');
        }).join('\n\n');
    }

    form.addEventListener('click', function(event) {
        var button = event.target.closest('button');
        if (!button) return;
        if (button.dataset.addVehicle) {
            addVehicle(button.dataset.addVehicle, button.dataset.label, button.dataset.seats);
        } else if (button.classList.contains('cost__remove')) {
            var vehicle = button.closest('.vehicle');
            field(vehicle, 'DELETE').checked = true;
            vehicle.hidden = true;
            update();
        } else if (button.id === 'transport-fill') {
            fill();
        } else if (button.id === 'transport-copy') {
            navigator.clipboard.writeText(overview()).then(function() {
                document.getElementById('transport-copied').textContent = 'Zkopírováno.';
            }, function() {
                document.getElementById('transport-copied').textContent = 'Kopírování se nepovedlo, prohlížeč ho nepovolil.';
            });
        } else if (button.id === 'transport-send') {
            if (!window.confirm('Poslat každému e-mail, čím, kdy a s kým jede?')) event.preventDefault();
        }
    });
    form.addEventListener('change', function(event) {
        if (event.target.classList.contains('js-ride')) rideChanged(event.target);
        else if (/-driver$/.test(event.target.name)) driverChanged(event.target.closest('.vehicle'));
        update();
    });
    vehicles.addEventListener('input', update);
    /* Enter in a field would save the form */
    form.addEventListener('keydown', function(event) {
        if (event.key === 'Enter' && event.target.tagName === 'INPUT') event.preventDefault();
    });

    vehicles.querySelectorAll('.vehicle').forEach(function(vehicle) { vehicle.hidden = field(vehicle, 'DELETE').checked; });
    update();
    rides.forEach(function(ride) { ride.value = ride.dataset.choice; if (ride.selectedIndex < 0) ride.value = ''; });
    update();
});
