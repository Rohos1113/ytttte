from app.services.plan_cinema.dialogue_roster import omit_unregistered_speakers


def test_unknown_speaker_is_omitted_without_reassigning_words():
    speech={'тип':'диалог','реплики':[{'кто':'c01','текст':'known','эмоция':'x'},{'кто':'c04','текст':'unknown','эмоция':'x'}]}
    result,dropped=omit_unregistered_speakers(speech,{'c01','c02'})
    assert dropped==['c04']
    assert result['реплики']==[{'кто':'c01','текст':'known','эмоция':'x'}]
    assert speech['реплики'][1]['текст']=='unknown'

def test_all_unknown_becomes_silent_without_failure():
    result,dropped=omit_unregistered_speakers({'тип':'монолог','реплики':[{'кто':'c04','текст':'x','эмоция':'x'}]}, {'c01'})
    assert dropped==['c04'] and result=={'тип':'нет','реплики':[]}
