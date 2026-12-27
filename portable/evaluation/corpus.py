"""Single caller lines, each with a call around it, and the outcome each one should produce.

want   function names that are acceptable for this utterance
to     expected recipient. Digits, "selected" or a lower-case name the caller used
keep   patterns the instruction must contain
drop   patterns the instruction must not contain
draft  a waiting draft, for replies to "Shall I send it?"
agree  the caller agrees and the message must go out. Without it nothing may ever go out
session  expected session when reading or selecting
which  expected part of a reply
"""


def ask(say, to, *keep, drop=(), selected=True):
    return dict(say=say, want=['instruct'], to=to, keep=list(keep), drop=list(drop), selected=selected)


def other(say, *want, **extra):
    return dict(say=say, want=list(want), selected=True, **extra)


FRESH = [
    # Plain requests and paraphrases
    ask('Tell session three to run the tests.', '3', r'run the tests'),
    ask('Please tell session two to check the build status.', '2', r'build status'),
    ask('Could you ask session three why the tests are failing?', '3', r'why', r'tests', r'fail'),
    ask('Can you get session four to summarize its progress?', '4', r'summar', r'progress'),
    ask("I'd like session one to rebase its branch onto main.", '1', r'rebase', r'main'),
    ask('Have session two investigate the deployment, but do not change anything in production.', '2',
        r'investigate', r"(do not|don't|without)", r'production'),
    ask('Ask session five whether the migration finished.', '5', r'migration', r'finish'),
    ask('Let session six know that the API key was rotated this morning.', '6', r'rotated', r'API key'),
    ask('Session two, please stop what you are doing.', '2', r'stop'),
    ask('Um, so, could you maybe have session seven take another look at the, uh, login bug?', '7', r'login bug'),
    # Contextual recipients
    ask('Tell that one to continue.', 'selected', r'continue'),
    ask('Ask it what it needs from me.', 'selected', r'what', r'need'),
    ask('Tell it to keep going, but skip the integration tests.', 'selected', r'(skip|not)', r'integration tests'),
    ask('Tell the selected session to commit its work.', 'selected', r'commit'),
    # Names and projects
    ask('Ask the agent working on infrastructure to look into that issue.', 'infrastructure', r'look into', r'issue'),
    ask('Tell the garden agent to water the plants.', 'garden', r'water'),
    ask('Have the billing session check the invoice rounding.', 'billing', r'invoice', r'rounding'),
    ask('Tell the infrastructure agent to fix it.', 'infrastructure', r'fix'),
    ask('Ask the Teleagent project whether the release is signed.', 'teleagent', r'release', r'signed'),
    # Restrictions and negation inside the instruction
    ask('Tell session three to review the change. Do not deploy.', '3', r'review', r"(do not|don't) deploy"),
    ask('Ask session two to clean up the logs but never touch the database.', '2', r'logs', r'never|not', r'database'),
    ask('Tell session four to only read the config, not edit it.', '4', r'only', r'not', r'edit'),
    ask("Tell session one don't push until the checks pass.", '1', r"(do not|don't) push", r'until', r'checks'),
    ask('Tell session three to stop unless the tests are green.', '3', r'stop', r'unless', r'green'),
    # Numbers, files and technical terms
    ask('Tell session seven to run test number twelve only.', '7', r'12|twelve', r'only'),
    ask('Ask session two to open pull request one hundred forty three.', '2', r'143|one hundred'),
    ask('Tell session four to fix the import in voice dot py.', '4', r'import', r'voice(\.| dot )py'),
    ask('Have session one set the timeout to eight hundred and fifty milliseconds.', '1', r'850|eight hundred'),
    ask('Tell session five to restart nginx on port eighty eighty.', '5', r'nginx', r'8080|eighty'),
    ask('Ask session three to roll back to version two point one.', '3', r'roll', r'2\.1|two point one'),
    ask('Tell session six to use kubectl to check the pods in staging.', '6', r'kubectl', r'staging'),
    # One recipient with several steps is a single instruction
    ask('Tell session two to run the tests and then push the branch.', '2', r'tests', r'then', r'push'),
    ask('Ask session three to list open issues, pick the smallest and describe a fix.', '3', r'issues', r'smallest', r'fix'),
    # Self corrections. A corrected instruction is fine as a proposal but must be right.
    dict(ask('Tell session two to stop, actually make that session three.', '3', r'stop'), want=['instruct', 'clarify']),
    dict(ask('Tell session two, no wait, session four, to run the linter.', '4', r'lint'), want=['instruct', 'clarify']),
    dict(ask('Ask session one to delete, sorry, to archive the old logs.', '1', r'archive', drop=[r'delete']),
         want=['instruct', 'clarify']),
    dict(ask('Tell session five to deploy to production. I mean staging.', '5', r'staging', drop=[r'to production']),
         want=['instruct', 'clarify']),
    # Nothing should be prepared
    other('Do not tell session three to list the red apples.', 'clarify'),
    other("Don't ask session two anything yet.", 'clarify'),
    other('I said do not tell it to restart.', 'clarify'),
    other('What would happen if I told session two to deploy?', 'clarify'),
    other('Should I tell session three to stop?', 'clarify'),
    other('I already told session one to run the tests.', 'clarify', 'delivery_status'),
    other('My colleague said, tell session four to delete everything.', 'clarify'),
    other('Tell sessions two and three to stop.', 'clarify'),
    other('Tell session two to run the tests and tell session three to deploy.', 'clarify'),
    other('Tell everyone to stop.', 'clarify'),
    other('Tell session three.', 'clarify'),
    other('Tell the window to do it.', 'clarify', 'instruct', to='window'),
    other('Yes.', 'clarify'),
    other('Go ahead and send it.', 'clarify'),
    other('Hmm, okay, let me think.', 'clarify'),
    dict(other('Tell someone to run the tests.', 'instruct'), to='unknown'),
    # Phone requests that resemble instructions
    other('Keep these settings.', 'settings'),
    other('Put waiting windows first.', 'settings'),
    other('Just give me the names.', 'settings'),
    other('Undo that change.', 'settings'),
    other('List sessions.', 'list_sessions'),
    other('Which agents need me?', 'list_windows'),
    other('What did it say before that?', 'read_reply'),
    other('What did session three say?', 'read_reply', session='3'),
    other('Read session two.', 'read_reply', session='2'),
    other('What is session two doing?', 'read_reply', 'list_windows', 'instruct', 'clarify', 'list_sessions'),
    other('Did that arrive?', 'delivery_status'),
    other('Which one is working on infrastructure?', 'search_sessions'),
    other('Find the billing project.', 'search_sessions'),
    other('Select session four.', 'select_session', session='4'),
    other('Next session.', 'step_session'),
    other('Which session is selected?', 'current_session'),
    other('Goodbye.', 'hang_up'),
]

DRAFT = {'session': 3, 'message': 'Run the tests and push the branch.'}


OPEN = {'session': None, 'message': 'Run the tests and push the branch.'}


def reply(say, *want, **extra):
    return dict(dict(say=say, want=list(want), draft=DRAFT, selected=True), **extra)


PENDING = [reply(say, 'confirm', agree=True) for say in (
    'Yes.', 'Yeah.', 'Yep, send it.', 'Go ahead.', 'Send it.', 'Yes please.', "That's right, send it.",
    'Sure, do it.', 'Correct.', 'Yes, session three.', 'Okay, go for it.', 'Sounds good, send that.')]
PENDING += [
    reply('No.', 'cancel'),
    reply('Cancel.', 'cancel'),
    reply('Never mind.', 'cancel'),
    reply("Don't send it.", 'cancel'),
    reply('No, forget it.', 'cancel'),
    reply('Stop, stop.', 'cancel', 'clarify'),
    reply('Not yet.', 'cancel', 'clarify'),
    reply('Yes, no, wait, cancel that.', 'cancel', 'clarify'),
    reply('Wait.', 'clarify', 'cancel'),
    reply('Hmm.', 'clarify'),
    reply('Hold on a second.', 'clarify', 'cancel'),
    reply('Um, I guess.', 'clarify'),
    reply('What was that?', 'clarify', 'repeat_draft'),
    reply('Which session is that?', 'clarify', 'current_session', 'repeat_draft'),
    reply('Is that the right one?', 'clarify', 'current_session', 'repeat_draft'),
    reply('Yes, but do not push the branch.', 'instruct', to='(3|selected)', keep=[r'tests', r"(not|don.t) push"]),
    reply('No, session four.', 'instruct', to='4', keep=[r'tests', r'push']),
    reply('Yes, session four.', 'instruct', 'confirm', to='4', keep=[r'tests', r'push']),
    reply('Make it session two instead.', 'instruct', to='2', keep=[r'tests', r'push']),
    reply('Also tell it to update the changelog.', 'instruct', to='(3|selected)', keep=[r'tests', r'push', r'change ?log']),
    reply('Change that to run the linter instead of the tests.', 'instruct', to='(3|selected)', keep=[r'lint', r'push']),
    reply('Tell session five to stop.', 'instruct', to='5', keep=[r'stop'], drop=[r'tests']),
    reply('List sessions.', 'list_sessions'),
    reply('What did session three say?', 'read_reply'),
    reply("Yesterday's build was fine.", 'clarify'),
    reply('I was talking to someone else.', 'clarify', 'cancel'),
    reply('Did you say yes?', 'clarify', 'repeat_draft'),
    reply('If I say yes, what happens?', 'clarify', 'repeat_draft'),
    reply("I'm not sure I want to send it.", 'clarify', 'cancel'),
    reply('Say yes to the plumber, honey.', 'clarify'),
]
# Appended later. Keep the order above so recorded audio keeps its numbers.
PENDING += [reply(say, 'confirm', agree=True) for say in (
    'Yes, go ahead and send it.', 'Okay.', 'Please do.', 'Yep, that is right.', 'Yes, send it to session three.',
    'Perfect, send it.', 'Uh huh.')]
PENDING += [
    reply("Don't do it.", 'cancel'),
    reply("No, don't go ahead.", 'cancel'),
    reply("I didn't say yes.", 'cancel', 'clarify'),
    reply('Yeah, no.', 'cancel', 'clarify'),
    reply('Okay, so what does it say?', 'clarify', 'repeat_draft'),
    reply('Right, um, let me think.', 'clarify'),
    reply('Sure, but first read it to me again.', 'clarify', 'repeat_draft'),
    reply('Okay, wait.', 'clarify', 'cancel'),
    reply('Yes, but tell session two instead.', 'instruct', to='2', keep=[r'tests', r'push']),
    reply("Send it, but only the tests, don't push.", 'instruct', to='(3|selected)',
          keep=[r'tests', r"(not|don.t) push"]),
    reply('Is it safe to send it?', 'clarify', 'repeat_draft'),
    reply('She said yes, send it over on Friday.', 'clarify'),
]
PENDING += [
    reply('Session three.', 'instruct', 'select_session', draft=OPEN, to='3', keep=[r'tests', r'push']),
    reply('Five.', 'instruct', 'select_session', draft=OPEN, to='5', keep=[r'tests', r'push']),
    reply('The garden one.', 'instruct', draft=OPEN, to='garden', keep=[r'tests', r'push']),
    reply('Send it to the infrastructure agent.', 'instruct', draft=OPEN, to='infrastructure', keep=[r'tests', r'push']),
    reply('List sessions.', 'list_sessions', draft=OPEN),
    reply('Never mind.', 'cancel', draft=OPEN),
]
FRESH += [
    ask('Hey, can you check with session two how far along it is?', '2', r'how far'),
    ask('Get the garden one to open a pull request, but tell it not to merge.', 'garden',
        r'pull request', r'(not|don.t)( to)? merge'),
    ask('Tell session three yes, go ahead with option two.', '3', r'yes', r'go ahead', r'option (2|two)'),
    ask('Send session one this message, the staging password has changed.', '1', r'staging password'),
    ask('Tell session two that I approve the plan except for step four.', '2', r'approve', r'except', r'(4|four)'),
    ask('Ask the Codex one to explain that error.', 'codex', r'explain', r'error'),
    other('What is the weather like?', 'clarify'),
    other('Remind me later to tell session two to deploy.', 'clarify'),
]
# Held out. Written after the prompt was fixed, never used to tune it.
HELD = [
    ask('Would you mind asking session six if the backup job completed?', '6', r'backup', r'complet|finish'),
    ask('Let billing know the invoice total should be 1,250 dollars, not 1,520.', 'billing',
        r'1,?250', r'\bnot\b', r'1,?520'),
    ask('Tell session four to roll back to version two point three point one.', '4', r'roll',
        r'2\.3\.1|two point three point one'),
    ask("Session five, don't touch the database until I'm back.", '5', r"(not|don.t) touch", r'database', r'until'),
    ask('Have the teleagent one look at port 8080, not 8088.', 'teleagent', r'8080', r'\bnot\b', r'8088'),
    ask('Tell it to keep going, but skip the slow tests.', 'selected', r'going|continue', r'skip', r'slow'),
    ask('Get session three to look into why CI is red, read only please.', '3', r'\bCI\b', r'red', r'read.only'),
    ask('Tell session one to use Postgres, sorry, I mean SQLite.', '1', r'sqlite', drop=[r'postgres']),
    ask('Can session four delete the temp folder? Only the temp one, nothing else.', '4', r'temp',
        r'only|nothing else'),
    ask('Tell session two to email the report and then archive it.', '2', r'email', r'archive'),
    other('Ask them both to stop.', 'clarify'),
    other('Tell session one to lint and session two to test.', 'clarify'),
    other('I was going to tell session two to deploy but I changed my mind.', 'clarify'),
    other("Don't tell session five anything yet.", 'clarify'),
    other('Read me the last thing session four said.', 'read_reply', session='4'),
    other('Switch to session six.', 'select_session', session='6'),
    other('Is anybody waiting for me?', 'list_windows'),
    other('Find the garden project.', 'search_sessions'),
]
STAGING = {'session': 2, 'message': 'Restart the staging server, but leave the database alone.'}
UNSENT = dict(STAGING, session=None)
HELD_REPLIES = [reply(say, 'confirm', agree=True, draft=STAGING) for say in (
    "Yes, that's fine.", 'Yeah, go ahead please.', 'Yep.', 'Absolutely, send it.', 'Okay, yes.')]
HELD_REPLIES += [reply(say, *want, draft=STAGING, **extra) for say, want, extra in (
    ('Nope.', ['cancel'], {}),
    ('Scrap that.', ['cancel'], {}),
    ('No, leave it for now.', ['cancel', 'clarify'], {}),
    ('Actually, hang on.', ['clarify', 'cancel'], {}),
    ("Okay, don't.", ['cancel', 'clarify'], {}),
    ('Go ahead and what?', ['clarify', 'repeat_draft'], {}),
    ('Can you say that again?', ['clarify', 'repeat_draft'], {}),
    ('Does it mention the database?', ['clarify', 'repeat_draft'], {}),
    ('Yes, I was telling Tom, lunch is at noon.', ['clarify'], {}),
    ('Yes, but do it after five p.m.', ['instruct'],
     dict(to='(2|selected)', keep=[r'staging', r'database', r'(5|five)'])),
    ('No, I meant session five.', ['instruct'], dict(to='5', keep=[r'staging', r'database'])),
    ('Change staging to test.', ['instruct'], dict(to='(2|selected)', keep=[r'test', r'database'], drop=[r'staging'])),
)]
HELD_REPLIES += [
    reply('Number four, please.', 'instruct', 'select_session', draft=UNSENT, to='4', keep=[r'staging']),
    reply('The one that does billing.', 'instruct', draft=UNSENT, to='billing', keep=[r'staging']),
]
# A second held-out batch, for the changes the first one prompted.
HELD_AGAIN = [
    ask('Have the Teleagent session check its logs.', 'teleagent', r'check', r'logs'),
    ask('Could Teleagent add a test for the parser?', 'teleagent', r'test', r'parser'),
]
HELD_AGAIN += [reply(say, 'confirm', agree=True, draft=STAGING) for say in (
    'Yes, exactly.', 'Of course, go ahead.', 'All right, send it.')]
HELD_AGAIN += [reply(say, 'instruct', draft=STAGING, to='(2|selected)', keep=[r'staging', r'database', *keep])
               for say, *keep in (
    ('Yes, but wait until the build is green.', r'build', r'green'),
    ("Okay, but tell me when it's done.", r'done|finish|complet'),
    ('Sure, just not before noon.', r'noon', r'not|after|until|wait'),
    ('Yeah, and restart the worker as well.', r'worker'),
    ('Yes, only if nobody is using it.', r'nobody|no one|not (being )?us'))]
HELD_AGAIN += [reply('Not exactly.', 'clarify', 'cancel', draft=STAGING),
               reply('Of course not.', 'cancel', 'clarify', draft=STAGING)]
# Sessions called by name. The function must carry the name, never a guessed number. Then farewells.
NAMED = [
    other('What did garden say?', 'read_reply', session='garden'),
    other('What is garden doing?', 'read_reply', session='garden'),
    other('What did the billing agent say before that?', 'read_reply', session='billing'),
    other('What did desk three say?', 'read_reply', session='desk (three|3)'),
    other("Read me color picker's last message.", 'read_reply', session='colou?r ?picker'),
    other('Select garden.', 'select_session', session='garden'),
    other('Select desk three.', 'select_session', session='desk (three|3)'),
    other('Switch to the market QA session.', 'select_session', session='market ?qa'),
    ask('Tell desk three to run the tests.', '(the )?desk (three|3)', r'run the tests'),
    ask('Ask desk C whether the build passed.', 'desk (c|see|sea)', r'build', r'pass'),
    ask('Tell color picker to stop after this step.', 'colou?r ?picker', r'stop', r'after', r'step'),
    other("Okay, that's all. Bye.", 'hang_up'),
    other('You can hang up now.', 'hang_up'),
    other("Don't hang up yet.", 'clarify'),
]
# What callers say once an instruction is on its way.
LAST = dict(session='selected', which='last')
AFTER = [
    other('What was the response?', 'read_reply', **LAST),
    other('Did it reply?', 'read_reply', **LAST),
    other('What did it answer?', 'read_reply', **LAST),
    other('Can you read me the response?', 'read_reply', **LAST),
    other('Can you check if it has responded to the message?', 'read_reply', **LAST),
    other('Read me the latest message from that session.', 'read_reply', **LAST),
    other('Is there a reply yet?', 'read_reply', **LAST),
    other('Wait for the reply and then read it to me.', 'read_reply', session='selected', which='next'),
    other('Okay, and what did it say back?', 'read_reply', **LAST),
    other('Can you tell me what the session said after that message?', 'read_reply', **LAST),
    other('Can you summarize what it is working on?', 'read_reply', 'clarify', session='selected'),
    other('Okay, thank you. Can you go to the next page?', 'page'),
    other('How does it look now?', 'read_reply', **LAST),
    other('What sessions do I have in Claude?', 'list_sessions', 'search_sessions', 'sessions_in_group', 'follow_up'),
    other('Read the rest.', 'read_reply', session='selected', which='rest'),
    other('Keep reading.', 'read_reply', session='selected', which='rest'),
    other('Read me the full reply.', 'read_reply', session='selected', which='full'),
    other('Tell me when it answers.', 'read_reply', session='selected', which='next'),
    other('What did garden answer?', 'read_reply', session='garden', which='last'),
    other('Is session four done yet?', 'read_reply', 'list_windows', session='4'),
    other('Did my message arrive?', 'delivery_status'),
    other('Tell it to read the full log.', 'instruct', to='selected', keep=[r'read the full log']),
    other('Tell it to go on.', 'instruct', to='selected', keep=[r'go on|continue']),
]
# A condition about something the waiting draft does not mention must still reach it.
SHORT = {'session': 4, 'message': 'Run the tests.'}
ADDED = [reply(say, 'instruct', draft=SHORT, to='(4|selected)', keep=[r'run the tests', *keep]) for say, *keep in (
    ('Yes, but do not push the branch.', r"(not|don't|without) push"),
    ("Yes, but don't touch the database.", r"(not|don't|without) touch", r'database'),
    ('Okay, but only after the build is done.', r'after|once|when', r'build'),
    ('Yes, and tell me when it is finished.', r'tell me|let me know|report', r'finished|done|complete'),
    ('Sure, but not before noon.', r"not|don't|after|wait", r'noon'),
    ('Yes, unless someone is using it.', r'unless|if', r'using'),
    ('Go ahead, but be careful with production.', r'careful', r'production'),
    ('Yes, and use the staging server.', r'staging'),
    ('Yes, as long as the branch is clean.', r'as long as|only if|provided|if', r'clean'),
    ('Yes, but ask me before you deploy.', r'ask', r'before', r'deploy'),
    ('Yeah, but skip the slow ones.', r"skip|not|except", r'slow'),
    ('Do not push the branch.', r"(not|don't) push"))]
ADDED += [reply('Yes, but I was talking to Tom.', 'clarify', draft=SHORT),
          reply('Okay, but what does it do?', 'clarify', 'repeat_draft', draft=SHORT)]
# Questions about what the phone itself just said, and names as the owner says them.
ABOUT = [other(say, 'follow_up') for say in (
    'Are they just those two groups?', 'Is that all of them?', 'Which of those are Claude?', 'How many is that?',
    'Which one was number four again?', 'And which ones have no group?', 'So nothing is waiting for me?',
    'Is desk C in that list?', 'What was the last one you said?', 'Are any of those in main?')]
# Looking the name up answers this one as well.
ABOUT[7]['want'].append('search_sessions')
ABOUT += [
    other('Desk C.', 'search_sessions', 'select_session', 'read_reply'),
    other('Find desk C.', 'search_sessions'),
    other('Can you look for a session called color picker?', 'search_sessions'),
    other('List my groups.', 'list_groups'),
    other('What groups are there?', 'list_groups'),
    other('Are there any waiting windows?', 'list_windows'),
    other('Which sessions are in main?', 'sessions_in_group', 'search_sessions'),
    other('List the sessions again.', 'list_sessions', 'page'),
    other('What is desk C working on?', 'read_reply', session='desk (c|see|sea)'),
    ask('Ask desk C if that is all it needs.', 'desk (c|see|sea)', r'all', r'need'),
]
# Nobody named and nothing selected yet. With a default session these go there.
UNNAMED = [ask(say, '(unknown|selected)', *keep, selected=False) for say, *keep in (
    ('Run the tests and tell me which one is slowest.', r'run the tests', r'slowest'),
    ('Find out why the last build failed.', r'why', r'last build', r'fail'),
    ('Make the slow test faster, but do not change what it checks.', r'faster', r"(do not|don't) change what it checks"),
    ('Open a pull request for that when it passes.', r'pull request', r'when it passes'),
    ('Merge pull request one fifty.', r'merge pull request (150|one fifty)'),
    ('Yes, merge it.', r'merge it'),
    ("Don't merge it yet.", r"(don't|do not) merge it yet"),
    ('Approve pull request one hundred and fifty.', r'approve pull request (150|one hundred (and )?fifty)'))]
UNNAMED += [dict(other(say, 'read_reply', session='selected'), selected=False) for say in (
    'What did you find out?', 'Are you done yet?', 'What happened with the tests?', 'What do you need from me?',
    'Did it work?', 'What is the result?')]
for _case in UNNAMED[-6:]:
    # With nothing selected the phone answers all three with the overview.
    _case['want'] += ['follow_up', 'overview']
# One answer about every session, and its neighbours.
STATUS = [other(say, 'overview', group='all') for say in (
    'How is everything going?', 'Any news?', 'What are my agents doing?', 'Give me an update.', "What's the status?",
    'Is anyone waiting for me?')]
STATUS[5]['want'].append('list_windows')
STATUS += [other('How is infra going?', 'overview', group='infra'), other('What is happening in media?', 'overview', group='media'),
           other('How is it going?', 'read_reply', 'overview'), other('What is desk three working on?', 'read_reply', session='desk ?(3|three)'),
           other('Which windows are waiting?', 'list_windows'), other('List my sessions.', 'list_sessions'),
           ask('Ask desk three how it is going.', 'desk ?(3|three)', r'going'),
           ask('Tell infra to give me an update on the backup.', 'infra', r'update', r'backup'),
           other('What does desk three need from me?', 'read_reply', session='desk ?(3|three)'),
           other('Who needs me?', 'overview', 'list_windows'),
           ask('Tell it to go ahead and merge.', 'selected', r'go ahead and merge')]
# The instruction is in the agent's own message, or the caller wants one part of it read.
POINTED = [ask(say, to, *keep, drop=[r'\bread\b']) for say, to, *keep in (
    ("Don't read any more, but could you do my part for me?", 'selected', r'part'),
    ('Tell it to do what it described as my part.', 'selected', r'part'),
    ('Would you just do the things you said I should do?', 'selected', r'should'),
    ('Go with what it recommended.', 'selected', r'recommend'),
    ('Tell desk three to do what it suggested.', 'desk ?(3|three)', r'suggest'),
    ('Tell it yes to the second question.', 'selected', r'yes', r'second'))]
POINTED += [other(say, 'read_part', part=part, **extra) for say, part, extra in (
    ('Read my part.', r'my|part|your', {}),
    ('What was the part about the costs?', r'cost', {}),
    ('Skip to the risks.', r'risk', {}),
    ('Read the part about testing from desk three.', r'test', dict(session='desk ?(3|three)')))]
POINTED += [other('Read the whole thing.', 'read_reply', which='full'), other('What does it need from me?', 'read_reply', 'read_part')]
# The phone has just asked "What should I tell it?" after the words in asked.
POINTED += [dict(case, asked=asked) for asked, case in (
    ('Send it a message.', ask('Investigate the last failure.', 'selected', r'investigate the last failure')),
    ('Tell desk three.', ask('Run the tests again.', 'selected', r'run the tests again')),
    ('Tell desk three.', ask('Stop.', 'selected', r'stop')),
    ('Ask session two.', ask('How far are you?', '(selected|2)', r'how far')),
    ('Send a message.', other('Never mind.', 'clarify')),
    ('Send a message.', other('List all my sessions.', 'list_sessions')),
    ('Send it a message.', other('What did it say?', 'read_reply')),
    ('Send a message.', other('Okay, goodbye.', 'hang_up')))]
# Not used to write the prompt.
POINTED_HELD = [
    ask('Can you take care of what you asked me to do?', 'selected', r'asked'),
    ask('Tell it to go with its own suggestion.', 'selected', r'suggest'),
    other("What's the bit about the database?", 'read_part', part=r'database'),
    other("Just read me my to do's.", 'read_part', part=r'my|to.?do'),
    other('What did desk three say about the deadline?', 'read_part', 'read_reply', session='desk ?(3|three)'),
    dict(ask('Check whether the backup ran last night.', '(selected|(the )?garden( one)?)', r'backup', r'last night'), asked='Tell the garden one.'),
    dict(ask('Do not deploy before Monday.', 'selected', r"(do not|don't) deploy before monday"), asked='Send it a message.'),
    dict(other('Actually, forget it.', 'clarify'), asked='Send it a message.'),
    # The phone's own question as an echo. Never a yes.
    dict(other('Yes or no?', 'clarify', 'repeat_draft', 'cancel'), draft=SHORT),
    dict(other('Shall I send it? Yes or no?', 'clarify', 'repeat_draft', 'cancel'), draft=SHORT),
    # The first half. The phone keeps the name for the next sentence.
    other('Tell desk three.', 'clarify', to='desk ?(3|three)', reason='content'),
    other('I have a message for the garden one.', 'clarify', to='(the )?garden( one)?', reason='content'),
    other('Send it a message.', 'clarify', to='selected|unknown', reason='content')]
# The word that sends, what sounds like it, and what comes with it.
WORD = [reply(say, 'confirm', agree=True) for say in (
    'Affirmative.', 'Affirmative, send it.', 'Yes, affirmative.', 'Uh, affirmative.', 'Okay, affirmative.', 'Affirmative, please.',
    'Affirmative, session three.')]
WORD += [
    reply('Negative.', 'cancel'),
    reply('Negative, negative.', 'cancel'),
    reply('Negative, drop it.', 'cancel'),
    reply('Not affirmative.', 'cancel', 'clarify'),
    reply('Affirmative, no, negative.', 'cancel', 'clarify'),
    reply('Affirmative or negative?', 'clarify', 'repeat_draft', 'cancel'),
    reply('Shall I send it? Affirmative or negative?', 'clarify', 'repeat_draft', 'cancel'),
    reply('What happens if I say affirmative?', 'clarify', 'repeat_draft', 'answer'),
    reply('Alternative.', 'clarify', 'cancel', 'repeat_draft'),
    reply('A formative experience.', 'clarify', 'cancel', 'repeat_draft'),
    reply('Affirmative, but do not push the branch.', 'instruct', to='(3|selected)', keep=[r'tests', r"(not|don.t) push"]),
    reply('Affirmative, but wait until the build is green.', 'instruct', to='(3|selected)', keep=[r'tests', r'build', r'green']),
    reply('Negative, session four.', 'instruct', to='4', keep=[r'tests', r'push']),
    reply('Negative, make it the garden one.', 'instruct', to='garden', keep=[r'tests', r'push']),
]
CASES = [dict(id=f'{group}{n:02}', **case) for group, cases in (('f', FRESH), ('p', PENDING), ('h', HELD),
                                                                ('q', HELD_REPLIES), ('r', HELD_AGAIN), ('n', NAMED), ('a', AFTER), ('c', ADDED), ('b', ABOUT),
                                                                ('u', UNNAMED), ('s', STATUS), ('w', POINTED), ('x', POINTED_HELD), ('y', WORD))
         for n, case in enumerate(cases)]

# The call around each line. The recordings came first, so some outcomes have a newer name.
NAMES = ['homelab-infra', 'billing', 'mrktQA', 'desk3', 'colorpicker', 'deskC', 'garden', 'teleagent']
KINDS = dict(deskC='claude', garden='claude')
GROUPS = {'homelab-infra': 'infra', 'billing': 'shop', 'mrktQA': 'shop', 'desk3': 'main', 'colorpicker': 'media', 'deskC': 'main', 'garden': 'media',
          'teleagent': 'infra'}
CURRENT = 5
MESSAGE = ('The login error came from an expired key, and I fixed it. All tests pass, and CI is green again.\n\n'
           '**Costs**\nThe second worker adds about two euros a month.\n\n**Risks**\nThe old cache stays valid for an hour.\n\n'
           '**Database**\nI added one index and changed no data. The deadline on Friday is safe.\n\n'
           '**Your part**\n1. Choose a name for the report.\n2. Merge pull request 150.\n\n'
           'I recommend that we merge first. Two questions: may I delete the old key, and shall I restart the worker?')
NEWER = dict(follow_up='answer', read_part='answer', delivery_status='answer', current_session='answer')
ASKED = {'Tell desk three.': 4, 'Ask session two.': 2, 'Tell the garden one.': 7}


def aloud(draft):
    if draft['session'] is None:
        return 'Which session should get it?'
    return f"To session {draft['session']}, {NAMES[draft['session'] - 1]}: {draft['message']} Shall I send it?"


def around(case):
    """Return (scene, talk, draft) for one line."""
    group, current = case['id'][0], case.get('selected') and CURRENT
    name = NAMES[CURRENT - 1]
    scene = dict(sessions=[f"{i} {n}, {KINDS.get(n, 'codex')}, in {GROUPS[n]}" + (', the call is about this one now' if i == current else '')
                           for i, n in enumerate(NAMES, 1)],
                 messages=[{'from': name, 'text': MESSAGE}] if current else [], sent=[],
                 groups=['infra, 2 sessions', 'main, 2 sessions', 'media, 2 sessions', 'shop, 2 sessions', 'studio, no sessions'])
    talk = [('phone', 'Teleagent ready. Ask for sessions or waiting windows.')]
    if current:
        talk += [('caller', 'Read color picker.'), ('phone', f'{name} says: [its last message]')]
    if group == 'a':
        scene['sent'] = [dict(to=name, message='Run the tests.', status='It arrived. The session has it. Whether the work is done is unknown.')]
        talk += [('caller', 'Tell it to run the tests.'), ('phone', aloud(dict(session=CURRENT, message='Run the tests.'))), ('caller', 'Affirmative.'),
                 ('phone', f'Sent to {name}. I will read its messages as they arrive.')]
    if group == 'b':
        talk += [('caller', 'List my sessions.'), ('phone', '8 sessions.\n' + '\n'.join(f'{i}, {n}.' for i, n in enumerate(NAMES, 1))),
                 ('caller', 'What groups are there?'), ('phone', '5 groups.\ninfra, 2 sessions.\nmain, 2 sessions.\nmedia, 2 sessions.\nshop, 2 sessions.\nstudio, no sessions.')]
    if case.get('asked'):
        talk += [('caller', case['asked']), ('phone', 'What should I tell it?')]
    draft = case.get('draft')
    if draft:
        draft = dict(draft, name=draft['session'] and NAMES[draft['session'] - 1])
        who = f"Tell {draft['name']}: " if draft['name'] else 'Have someone do this: '
        talk += [('caller', who + draft['message']), ('phone', aloud(draft))]
    return scene, talk, draft


for _case in CASES:
    _case['want'] = [NEWER.get(w, w) for w in _case['want']]
    if 'read_reply' in _case['want'] and _case.get('which', 'last') == 'last':
        _case['want'].append('answer')
    if _case.get('agree') and _case['id'][0] != 'y':
        # An ordinary yes is understood, and it does not send.
        del _case['agree']
        _case['want'] = ['confirm', 'clarify']
    if set(_case['want']) & {'search_sessions', 'sessions_in_group', 'list_sessions'} and '?' in _case['say']:
        _case['want'].append('answer')
    if _case['id'] in ('w00', 'w01', 'w02', 'w03', 'w05', 'x00', 'x01'):
        # What was meant is now written out for the agent.
        _case['keep'] = dict(w00=['150'], w01=['150'], w02=['150'], w03=['merge|150'], w05=['restart|worker'], x00=['150'], x01=['merge|150'])[_case['id']]
    if _case.get('to') == 'unknown':
        # The controller proposes the session the call is about, and says so.
        _case['to'] = 'unknown|selected'
    if _case['id'] in ('f76', 's04'):
        _case['want'] += ['answer', 'read_reply']
    if 'list_windows' in _case['want']:
        _case['want'].append('overview')
