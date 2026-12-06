# v1.1 voice evaluation

The automated suite uses mocked ADK transcripts and browser recordings. Every spoken language below is a test target. Record real results before making support claims.

## Restricted smoke matrix

Use a fresh synthetic session per case. Record actual microphone audio on desktop Chromium and a mobile browser, keeping the spoken language and pronunciation natural. Start with ORD-1042 and the typed examples in the regression suite.

| Voice target | Read aloud | What to verify |
|---|---|---|
| English | Order one zero four two. Eight pallets delivered, two damaged. Notify the manager and create a replacement task. | Order remains ORD-1042 and the count is 8, even though the identifier was spoken as individual digits. |
| Hindi | ऑर्डर एक हज़ार बयालीस में से आठ पैलेट डिलीवर हुए। दो पैलेट खराब हैं। मैनेजर को बताइए और रिप्लेसमेंट टास्क बनाइए। | Original Hindi transcript is visible. |
| Hinglish | Order 1042 ke 10 pallets mein se 8 deliver ho gaye hain. Baaki 2 damaged hain aur warehouse mein return kar diye. Manager ko notify kar do aur replacement task create karo. | Original code switching and requested return context are preserved. |
| Marathi | ऑर्डर क्रमांक एक हजार बेचाळीस. आठ पॅलेट पोहोचले. दोन पॅलेट खराब आहेत. मॅनेजरला कळवा आणि रिप्लेसमेंट टास्क तयार करा. | Order and Marathi count preserve their meanings. |
| Kannada | ಆರ್ಡರ್ ಒಂದು ಸಾವಿರ ನಲವತ್ತೆರಡು. ಎಂಟು pallets ತಲುಪಿದವು. ಎರಡು pallets ಗೆ ಹಾನಿ. Manager ಗೆ ತಿಳಿಸಿ ಮತ್ತು replacement task ರಚಿಸಿ. | Order, count and code-mixed business terminology are preserved. |
| Telugu | ఆర్డర్ ఒకటి సున్నా నాలుగు రెండు. ఎనిమిది pallets చేరాయి. రెండు pallets దెబ్బతిన్నాయి. Manager కి చెప్పి replacement task సృష్టించండి. | Spoken digits and Telugu count are preserved. |

For each positive case, check 10 expected, 8 delivered and 2 outstanding pallets, a damaged condition, the requested English replacement task and an eligible simulated escalation. Review the language observation and original transcript. Verify approval remains blocked before voice acknowledgement and still requires the Approve button.

Repeat with a hesitant choice between two order numbers, two conflicting delivered counts, a count above 10, and explicitly different units. Clarification should keep the original transcript, produce a new plan revision, and reject approval for the previous revision.

## Recording checks

- Deny microphone permission and check the text fallback. Grant permission again and retry.
- Stay silent for longer than the configured threshold before speaking. The clip should continue recording until sustained activity is detected.
- Speak briefly then pause for about two seconds. The browser should stop at a preview with no upload. Confirm the clip plays, then use Analyze recording.
- Try steady background noise, manual stop, cancel during recording, record again from preview, reset the session during upload, and reach the 60-second limit. Check microphone indicators and check that the new session stays clear of stale responses.
- Disable automatic silence stop and test manual stop. If monitoring is unsupported, check that the browser offers manual recording and playback or text fallback.
- Record the shown timings alongside browser, microphone, language and result. Separate transport and application observations from cold/warm benchmark claims.

Record results per sample with transcript fidelity, entity/quantity fidelity, detection label, policy outcome, recorder outcome, and any timing samples. Treat untested rows as pending.
