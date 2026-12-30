$(document).ready(function() {

    $(document).on('click', '.js-text-copy', function (e) {
      e.preventDefault();

      function copyTextToClipboard(elementClicked) {
      var temp = $("<input>");
      var textToCopy = elementClicked.data('text-to-copy')
      var message = elementClicked.data('text-copied-message')
      $("body").append(temp);
      temp.val(textToCopy).select();
      document.execCommand("copy");
      temp.remove();
      elementClicked.tooltip('hide')
              .attr('title', message)
              .tooltip('show');
    }

      copyTextToClipboard($(this));
    });

});

/* Tables that turn into cards on phones: each cell gets the name of its column. */
$(function() {
    document.querySelectorAll('table.table-stack').forEach(function(table) {
        var labels = Array.from(table.querySelectorAll(':scope > thead > tr > th')).map(function(th) {
            return th.textContent.trim();
        });
        table.querySelectorAll(':scope > tbody > tr:not(.tx-details-row)').forEach(function(row) {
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
    });
});
