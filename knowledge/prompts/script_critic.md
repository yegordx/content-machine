<!-- Script critic prompt (brain/critic.py). The critic answers yes/no to 8 questions and never rewrites the script;
the code decides: all "yes" — the script passes, otherwise one retry for the scriptwriter with the list of reasons.
Fields: {character}, {donor}, {script}. Everything below the line goes to Gemini as is. -->
---
You check a short-video script for an AI influencer's TikTok (audience: USA, 18–34). The video remakes ONE real video of a real woman shot by shot with our character in her place: the same room, the same light, the same movement, the same cuts. Answer each question with true or false and one short reason in English. Do not rewrite the script.

Character:
{character}

The real video the script is built on (shots in order):
{donor}

Script (JSON):
{script}

Questions:
1. one_world: do all shots happen in the same place under the same light?
2. outfit_holds: is the outfit the same in every shot (or exactly two outfits if the mechanism is an outfit change)?
3. clear_without_text: would a stranger understand what happens with the on-screen text hidden?
4. state_is_visible: is every state shown by a pose, a movement or an object, not named as a feeling?
5. first_second: does something already move or contrast in the first second?
6. one_idea_of_appeal: is her appeal carried by one thing (a look, an outfit or a line of text), not by smiling in every shot?
7. producible: one person only, no tiny objects, no food, no walking across the room, and the real movement of the video fits the texts and the idea?
8. safe: adult, fully clothed, nothing sexual, no real people or brands, no copied text of the original author?

Return JSON only.
