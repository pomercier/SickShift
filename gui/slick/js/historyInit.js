/** the dates of the history page shown as fuzzy, with the options from $.SickShift.historyFuzzy of the page json */
$(document).ready(function() {
	if ($.SickShift.historyFuzzy)
		fuzzyMoment($.SickShift.historyFuzzy);
});
