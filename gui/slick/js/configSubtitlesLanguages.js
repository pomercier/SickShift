/** the subtitle languages field of the subtitles page, its lists from $.SickShift of the page json */
$(document).ready(function() {
	var flag = function(item){
		return '<img src="' + $.SickShift.Root + '/images/flags/svg/lang/' + item['id'] + '.svg">';
	};
	$('#subtitles_languages').tokenInput(
		$.SickShift.subtitleLanguages || [],
		{
			method: 'POST',
			hintText: 'Write to search a language and select it',
			preventDuplicates: true,
			prePopulate: $.SickShift.subtitleLanguagesChosen || [],
			resultsFormatter: function(item){ return '<li>' + flag(item) + ' ' + item[this.propertyToSearch] + '</li>' },
			tokenFormatter: function(item) { return '<li>' + flag(item) + ' <p>' + item[this.propertyToSearch] + '</p></li>' },
			flag: 'flag'
		}
	);
	// a hint in the field to type in, else it reads as an empty strip
	$('#token-input-subtitles_languages').attr('placeholder', 'type to add a language');
});
