from django.utils.translation import gettext_lazy as _

# Django calls the empty choice "Neznámé", in a filter it means that it does not matter
YES_NO_CHOICES = [('unknown', _('Vše')), ('true', _('Ano')), ('false', _('Ne'))]



def add_class(widget, css_class):
    """ Helper function - adds CSS class to widget

    """
    attrs = widget.attrs or {}
    if 'class' in attrs:
        attrs['class'] = '%s %s' % (attrs['class'], css_class)
    else:
        attrs['class'] = css_class
    widget.attrs = attrs
