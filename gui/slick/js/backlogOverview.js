/** the backlog overview: a show picked scrolls to its rows, and dates as fuzzy with the options from
 * $.SickShift.backlogFuzzy of the page json */
$(document).ready(function()
{
	$('#pickShow').change(function(){
		var id = $(this).val();
		if (id) {
			$('html,body').animate({scrollTop: $('tr[id="show-' + id + '"').offset().top -25},'slow');
		}
	});

	if ($.SickShift.backlogFuzzy)
		fuzzyMoment($.SickShift.backlogFuzzy);
});
