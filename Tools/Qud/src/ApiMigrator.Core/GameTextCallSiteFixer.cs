using System.Text;
using System.Text.RegularExpressions;

namespace ApiMigrator.Core;

/// <summary>
/// High-confidence GameText migrations for obsolete message helpers (Hacking/Gadgets shapes):
/// interpolated <c>.t()</c>/<c>.its</c> in MessageQueue/Popup, interpolated
/// <c>$"{go.The}{go.ShortDisplayName}"</c> (CS0618), <c>x =&gt; x.an()</c>,
/// simple <c>DidX("verb"…)</c>, and <c>recv.Poss("word") + "…"</c>.
/// Ambiguous sites stay for dump + ManualAdvice. Ensures <c>using XRL.World.Text</c> and
/// <c>using XRL</c> (StartReplace extension) when edits fire.
/// Does <b>not</b> rewrite <c>XRL.The.Game</c> / <c>XRL.The.Player</c> (static helper class).
/// </summary>
public static class GameTextCallSiteFixer
{
    public const string FixRuleName =
        "GameText call sites (.t/.its/.an/DidX/XDidY/Poss → StartReplace/EmitMessage)";

    /// <summary>
    /// Prior buggy Apply rewrote <c>XRL.The</c> (static) as GameObject article GameText.
    /// Undo that exact mangled form so re-running migrate is safe.
    /// </summary>
    public const string RepairXrlTheRuleName =
        "Repair mangled XRL.The (static helper, not GameObject.The)";

    static readonly Regex MsgCallOpen = new(
        @"(?<call>MessageQueue\.AddPlayerMessage|Popup\.Show|IComponent<\s*GameObject\s*>\.AddPlayerMessage)\s*\(\s*\$""",
        RegexOptions.Compiled);

    static readonly Regex AnLambda = new(
        @"\(\s*(?<x>\w+)\s*=>\s*\k<x>\.an\(\s*\)\s*\)",
        RegexOptions.Compiled);

    static readonly Regex DidXCall = new(
        @"(?<![A-Za-z0-9_])(?:(?:this|base)\.)?(?:IComponent\s*<\s*GameObject\s*>\s*\.)?DidX\s*(?<paren>\()",
        RegexOptions.Compiled);

    static readonly Regex XDidYCall = new(
        @"(?:IComponent\s*<\s*GameObject\s*>\s*\.)?XDidY\s*(?<paren>\()",
        RegexOptions.Compiled);

    static readonly Regex PossConcat = new(
        @"(?<recv>(?:this\.)?\w+(?:\.\w+)*)\.Poss\s*\(\s*""(?<word>[A-Za-z][\w\-]*)""\s*\)\s*\+\s*""(?<rest>(?:[^""\\]|\\.)*)""",
        RegexOptions.Compiled);

    // "…" + go.The/the + go.ShortDisplayName[WithoutTitles] + "…"
    static readonly Regex TheShortNameConcat = new(
        @"""(?<pre>(?:[^""\\]|\\.)*)""\s*\+\s*(?<recv>(?:this\.)?\w+(?:\.\w+)*)\.(?<art>The|the)\s*\+\s*\k<recv>\.ShortDisplayName(?:WithoutTitles|(?<single>Single))?(?!\w)\s*\+\s*""(?<post>(?:[^""\\]|\\.)*)""",
        RegexOptions.Compiled);

    // go.The/the + go.ShortDisplayName[WithoutTitles|Single] mid-expression (XDidY Extra, etc.)
    // (?!\w): without it "ShortDisplayNameSingle" matched as "ShortDisplayName" and the rewrite left a stray
    // "Single" behind the call (uncompilable). Single maps to the :single name option.
    static readonly Regex TheShortNameMid = new(
        @"(?<recv>(?:this\.)?\w+(?:\.\w+)*)\.(?<art>The|the)\s*\+\s*\k<recv>\.ShortDisplayName(?:WithoutTitles|(?<single>Single))?(?!\w)",
        RegexOptions.Compiled);

    // "…" + go.poss("word")  (trailing, no further concat required)
    static readonly Regex PossInConcat = new(
        @"""(?<pre>(?:[^""\\]|\\.)*)""\s*\+\s*(?<recv>(?:this\.)?\w+(?:\.\w+)*)\.poss\s*\(\s*""(?<word>[A-Za-z][\w\-]*)""\s*\)",
        RegexOptions.Compiled | RegexOptions.IgnoreCase);

    // (?<nc>\?)? : a null-conditional call (go?.t() ?? "it") is the same obsolete method; it is rewritten to an
    // explicit null test, see FixSimpleObjectTextCalls.
    static readonly Regex SimpleObjectTextCall = new(
        @"(?<recv>(?:this|base|[A-Za-z_]\w*)(?:\.[A-Za-z_]\w*)*(?:\[[^\]\r\n]+\])?)(?<nc>\?)?\.(?<method>t|an|does|Does|poss|Poss)\s*(?<paren>\()",
        RegexOptions.Compiled);

    static readonly Regex MakeTitleCaseCall = new(
        @"Grammar\.MakeTitleCase\s*(?<paren>\()",
        RegexOptions.Compiled);

    static readonly Regex GetLiquidNameCall = new(
        @"(?<recv>(?:this|base|[A-Za-z_]\w*)(?:\.[A-Za-z_]\w*)*)\.GetLiquidName\s*(?<paren>\()",
        RegexOptions.Compiled);

    public static (string Content, int EditCount) Fix(string content)
    {
        if (string.IsNullOrEmpty(content))
            return (content, 0);

        var edits = 0;
        var working = RepairMangledXrlThe(content, ref edits);
        working = FixInterpolatedMessages(working, ref edits);
        working = FixInterpolatedTheShortName(working, ref edits);
        working = FixSimpleObjectTextCalls(working, ref edits);
        working = FixMakeTitleCase(working, ref edits);
        working = FixGetLiquidName(working, ref edits);
        working = FixAnLambdas(working, ref edits);
        working = FixSimpleDidX(working, ref edits);
        working = FixSimpleXDidY(working, ref edits);
        working = FixSimpleXDidYToZ(working, ref edits);
        working = FixPossConcat(working, ref edits);
        working = FixTheShortNameConcat(working, ref edits);
        working = FixTheShortNameMid(working, ref edits);
        working = FixPossInConcat(working, ref edits);
        working = FixGetVerb(working, ref edits);
        working = FixInitLowerIfArticle(working, ref edits);
        working = FixTargetSelfConfirm(working, ref edits);
        working = FixPronounProperties(working, ref edits);
        working = FixPronounNameConcat(working, ref edits);
        working = FixSimpleDidXToY(working, ref edits);
        working = FixEffectParentObjectSubjects(working, ref edits);
        working = RemoveNowUnusedMessageLocals(working, ref edits);
        // Tidy only what this run produced: a file with no edits is returned untouched below.
        if (edits > 0)
            working = MergeAdjacentReplacers(working);

        if (edits == 0)
            return (content, 0);

        var (withUsing, _) = UsingInserter.EnsureUsings(working, UsingInserter.UsingsForStartReplace(working));
        return (withUsing, edits);
    }

    // ---- Merging the one-word replacer fragments the passes above produce --------------------------------
    //
    // Each pass rewrites a single call, so a message built by concatenation came out as one builder per word:
    //   "=object.Does:coat=".StartReplace().SetObject(actor).ToString() + " " +
    //   "=object.the.name=".StartReplace().SetObject(weapon).ToString() + " with venom."
    // which works but allocates a builder per fragment and is hard to read. This pass folds neighbours into
    // one template, the way the game's own code writes it:
    //   "=subject.Does:coat= =object.the.name= with venom.".StartReplace().SetSubject(actor).SetObject(weapon).ToString()
    // It only joins plain string literals (no '=', which the replacer would read as a variable) and fragments
    // whose arguments fit the subject/object pair; anything else is left as it was.

    const string ReplacerFragmentPattern =
        @"""(?<t>(?:[^""\\]|\\.)*)""\.StartReplace\(\)(?<sets>(?:\.Set(?:Subject|Object)\([\w\.\[\]]+\)){1,2})\.ToString\(\)";

    const string PlainLiteralPattern = @"""(?<lit>(?:[^""\\=]|\\.)*)""";

    static readonly Regex FragmentThenLiteral = new(
        ReplacerFragmentPattern + @"\s*\+\s*" + PlainLiteralPattern + @"(?=\s*(?:[+),;:\]}]|$))",
        RegexOptions.Compiled | RegexOptions.Multiline);

    static readonly Regex LiteralThenFragment = new(
        @"(?<![\w$@""\\])" + PlainLiteralPattern + @"\s*\+\s*" + ReplacerFragmentPattern,
        RegexOptions.Compiled);

    static readonly Regex FragmentThenFragment = new(
        ReplacerFragmentPattern + @"\s*\+\s*" +
        ReplacerFragmentPattern.Replace("<t>", "<t2>").Replace("<sets>", "<sets2>"),
        RegexOptions.Compiled);

    static readonly Regex SetterCall = new(@"\.Set(?<role>Subject|Object)\((?<recv>[\w\.\[\]]+)\)", RegexOptions.Compiled);

    internal static string MergeAdjacentReplacers(string content)
    {
        // Every merge removes one "+", so this terminates; the cap is only a guard.
        for (var pass = 0; pass < 64; pass++)
        {
            var before = content;
            content = FragmentThenLiteral.Replace(content, m =>
                HitFilter.IsInsideComment(before, m.Index)
                    ? m.Value
                    : Fragment(m.Groups["t"].Value + m.Groups["lit"].Value, m.Groups["sets"].Value));
            var mid = content;
            content = LiteralThenFragment.Replace(content, m =>
                HitFilter.IsInsideComment(mid, m.Index)
                    ? m.Value
                    : Fragment(m.Groups["lit"].Value + m.Groups["t"].Value, m.Groups["sets"].Value));
            var late = content;
            content = FragmentThenFragment.Replace(content, m =>
                HitFilter.IsInsideComment(late, m.Index)
                    ? m.Value
                    : JoinFragments(m.Groups["t"].Value, m.Groups["sets"].Value,
                          m.Groups["t2"].Value, m.Groups["sets2"].Value) ?? m.Value);
            if (ReferenceEquals(content, before) || content == before)
                break;
        }
        return content;
    }

    static string Fragment(string template, string setters) =>
        "\"" + template + "\".StartReplace()" + setters + ".ToString()";

    static string Setters(string? subject, string? obj) =>
        (subject is null ? "" : ".SetSubject(" + subject + ")") + (obj is null ? "" : ".SetObject(" + obj + ")");

    static string Retarget(string template, string fromRole, string toRole) =>
        fromRole == toRole
            ? template
            : template.Replace("=" + fromRole.ToLowerInvariant() + ".", "=" + toRole.ToLowerInvariant() + ".", StringComparison.Ordinal);

    /// <summary>
    /// One template for two neighbouring fragments, or null when their arguments don't fit a single
    /// subject/object pair (three different objects, or the same role already taken by another object).
    /// </summary>
    static string? JoinFragments(string t1, string sets1, string t2, string sets2)
    {
        // "=verb:x=" with no owner agrees with whatever the subject is; moving arguments around under it
        // would change which noun it follows, so such fragments are left alone.
        if (t1.Contains("=verb:", StringComparison.Ordinal) || t2.Contains("=verb:", StringComparison.Ordinal))
            return null;

        string? subject = null, obj = null;
        foreach (Match s in SetterCall.Matches(sets1))
        {
            if (s.Groups["role"].Value == "Subject") subject = s.Groups["recv"].Value;
            else obj = s.Groups["recv"].Value;
        }

        // A lone object in the first fragment becomes the subject of the joined template, so a second
        // argument has somewhere to go and the sentence reads subject-first.
        if (subject is null && obj is not null)
        {
            t1 = Retarget(t1, "Object", "Subject");
            subject = obj;
            obj = null;
        }

        var second = SetterCall.Matches(sets2);
        // Place every argument of the second fragment before touching its template, so a subject/object
        // swap can't rename a token twice.
        var moves = new List<(string From, string To)>();
        foreach (Match s in second)
        {
            var role = s.Groups["role"].Value;
            var recv = s.Groups["recv"].Value;
            string target;
            if (recv == subject) target = "Subject";
            else if (recv == obj) target = "Object";
            else if (subject is null) { subject = recv; target = "Subject"; }
            else if (obj is null) { obj = recv; target = "Object"; }
            else return null;
            moves.Add((role, target));
        }
        if (moves.Count == 2 && moves[0].From != moves[0].To && moves[1].From != moves[1].To)
        {
            // Both roles swap: go through a placeholder.
            t2 = t2.Replace("=subject.", "=\u0001.", StringComparison.Ordinal)
                   .Replace("=object.", "=subject.", StringComparison.Ordinal)
                   .Replace("=\u0001.", "=object.", StringComparison.Ordinal);
        }
        else
        {
            foreach (var (from, to) in moves)
                t2 = Retarget(t2, from, to);
        }

        return Fragment(t1 + t2, Setters(subject, obj));
    }

    static string FixInterpolatedMessages(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;

        foreach (Match open in MsgCallOpen.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, open.Index))
                continue;

            var quoteOpen = open.Index + open.Length - 1; // "
            if (!TryFindInterpolatedStringEnd(content, quoteOpen, out var quoteClose))
                continue;

            var inner = content[(quoteOpen + 1)..quoteClose];
            if (!TryRewriteInterpolation(inner, out var rewrittenInner, out var subjectExpr))
                continue;

            var j = quoteClose + 1;
            while (j < content.Length && char.IsWhiteSpace(content[j])) j++;
            if (j >= content.Length || content[j] != ')')
                continue;
            j++;

            sb.Append(content, last, open.Index - last);
            sb.Append(open.Groups["call"].Value)
                .Append("(\"")
                .Append(rewrittenInner)
                .Append("\".StartReplace().SetSubject(")
                .Append(subjectExpr)
                .Append(").ToString())");
            last = j;
            localEdits++;
        }

        if (localEdits == 0)
            return content;

        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static bool TryFindInterpolatedStringEnd(string content, int openQuoteIndex, out int closeQuoteIndex)
    {
        closeQuoteIndex = -1;
        if (openQuoteIndex < 0 || openQuoteIndex >= content.Length || content[openQuoteIndex] != '"')
            return false;

        var i = openQuoteIndex + 1;
        var braceDepth = 0;
        while (i < content.Length)
        {
            var c = content[i];
            if (c == '\\' && braceDepth == 0)
            {
                i += 2;
                continue;
            }

            if (braceDepth == 0 && c == '{' && i + 1 < content.Length && content[i + 1] == '{')
            {
                i += 2;
                continue;
            }

            if (braceDepth == 0 && c == '}' && i + 1 < content.Length && content[i + 1] == '}')
            {
                i += 2;
                continue;
            }

            if (c == '{' && braceDepth == 0)
            {
                braceDepth = 1;
                i++;
                continue;
            }

            if (braceDepth > 0)
            {
                if (c == '{') braceDepth++;
                else if (c == '}') braceDepth--;
                i++;
                continue;
            }

            if (c == '"')
            {
                closeQuoteIndex = i;
                return true;
            }

            i++;
        }

        return false;
    }

    static readonly Regex InterpolatedTheShortName = new(
        @"^(?<pre>(?:[^{\\]|\\.|\{\{|\}\})*)\{(?<recv>(?:this\.)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.(?<art>The|the)\}\{\k<recv>\.ShortDisplayName(?:WithoutTitles)?\}(?<post>.*)$",
        RegexOptions.Compiled | RegexOptions.Singleline);

    /// <summary>
    /// <c>$"{go.The}{go.ShortDisplayName} …"</c> is skipped by pronoun-property rewrite
    /// (HitFilter treats interpolation holes as inside a string). CS0618 GameObject.The.
    /// </summary>
    static string FixInterpolatedTheShortName(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var local = 0;
        var i = 0;
        while (i < content.Length - 1)
        {
            if (content[i] != '$' || content[i + 1] != '"')
            {
                i++;
                continue;
            }
            if (HitFilter.IsInsideComment(content, i))
            {
                i++;
                continue;
            }

            var quoteOpen = i + 1;
            if (!TryFindInterpolatedStringEnd(content, quoteOpen, out var quoteClose))
            {
                i++;
                continue;
            }

            var inner = content[(quoteOpen + 1)..quoteClose];
            if (!TryRewriteTheShortNameInterpolation(inner, out var rewritten, out var recv, out var keepDollar))
            {
                i = quoteClose + 1;
                continue;
            }

            sb.Append(content, last, i - last);
            if (keepDollar)
                sb.Append('$');
            sb.Append('"').Append(rewritten)
                .Append("\".StartReplace().SetObject(")
                .Append(recv)
                .Append(").ToString()");
            last = quoteClose + 1;
            local++;
            i = last;
        }

        if (local == 0)
            return content;

        edits += local;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static bool TryRewriteTheShortNameInterpolation(
        string inner, out string rewritten, out string recv, out bool keepDollar)
    {
        rewritten = "";
        recv = "";
        keepDollar = false;
        var m = InterpolatedTheShortName.Match(inner);
        if (!m.Success)
            return false;
        recv = m.Groups["recv"].Value;
        if (!IsSafeReceiver(recv))
            return false;
        var post = m.Groups["post"].Value;
        rewritten = m.Groups["pre"].Value + TheNameToken(m.Groups["art"].Value) + post;
        keepDollar = HasInterpolationHole(post);
        return true;
    }

    static bool HasInterpolationHole(string s)
    {
        for (var i = 0; i < s.Length; i++)
        {
            if (s[i] != '{')
                continue;
            if (i + 1 < s.Length && s[i + 1] == '{')
            {
                i++;
                continue;
            }
            return true;
        }
        return false;
    }

    static string TheNameToken(string art, bool single = false) =>
        "=object." + (art == "The" ? "The" : "the") + ".name" + (single ? ":single=" : "=");

    static bool TryRewriteInterpolation(string inner, out string rewritten, out string subjectExpr)
    {
        rewritten = "";
        subjectExpr = "";

        var m = Regex.Match(inner,
            @"^\{(?<go>[^{}]+)\.t\(\)\} \{isOrAre\} organic and \{doOrDoes\} (?<rest>.*)$");
        if (m.Success)
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = $"=subject.the.name= =subject.verb:are= organic and =subject.verb:do= {m.Groups["rest"].Value}";
            return IsSafeReceiver(subjectExpr);
        }

        m = Regex.Match(inner,
            @"^\{(?<go>[^{}]+)\.t\(\)\} \{isOrAre\} not robotic and \{hasOrHave\} (?<rest>.*)$");
        if (m.Success)
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = $"=subject.the.name= =subject.verb:are= not robotic and =subject.verb:have= {m.Groups["rest"].Value}";
            return IsSafeReceiver(subjectExpr);
        }

        m = Regex.Match(inner, @"^\{(?<go>[^{}]+)\.t\(\)\} \{isOrAre\} (?<rest>.*)$");
        if (m.Success && !m.Groups["rest"].Value.Contains('{'))
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = $"=subject.the.name= =subject.verb:are= {m.Groups["rest"].Value}";
            return IsSafeReceiver(subjectExpr);
        }

        m = Regex.Match(inner, @"^\{(?<go>[^{}]+)\.t\(\)\} \{hasOrHave\} (?<rest>.*)$");
        if (m.Success && !m.Groups["rest"].Value.Contains('{'))
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = $"=subject.the.name= =subject.verb:have= {m.Groups["rest"].Value}";
            return IsSafeReceiver(subjectExpr);
        }

        m = Regex.Match(inner, @"^\{(?<go>[^{}]+)\.its\} (?<rest>.*)$");
        if (m.Success && !m.Groups["rest"].Value.Contains('{'))
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = $"=subject.its= {m.Groups["rest"].Value}";
            return IsSafeReceiver(subjectExpr);
        }

        m = Regex.Match(inner, @"^You fail to (?<verb>[^{]+)\{(?<go>[^{}]+)\.its\} (?<rest>.*)$");
        if (m.Success && !m.Groups["rest"].Value.Contains('{'))
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = $"You fail to {m.Groups["verb"].Value}=subject.its= {m.Groups["rest"].Value}";
            return IsSafeReceiver(subjectExpr);
        }

        m = Regex.Match(inner, @"^\{(?<go>[^{}]+)\.t\(\)\}$");
        if (m.Success)
        {
            subjectExpr = m.Groups["go"].Value.Trim();
            rewritten = "=subject.the.name=";
            return IsSafeReceiver(subjectExpr);
        }

        return false;
    }

    static bool IsSafeReceiver(string expr) =>
        !string.IsNullOrWhiteSpace(expr) &&
        expr is not "null" and not "true" and not "false" &&
        Regex.IsMatch(expr, @"^[\w\.]+(?:\[[^\]]+\])?$");

    static string FixSimpleObjectTextCalls(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var local = 0;
        foreach (Match m in SimpleObjectTextCall.Matches(content))
        {
            if (m.Index < last || HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;

            // A match that starts right after '.' is the tail of a receiver the pattern cannot express
            // (Find().t(), a?.b.t()). Rewriting it left the head dangling in front of a string literal.
            if (m.Index > 0 && content[m.Index - 1] == '.')
                continue;

            var recv = m.Groups["recv"].Value;
            if (!IsSafeReceiver(recv) || recv is "XRL" or "Grammar")
                continue;
            if (!CallArgParser.TryParseArgumentList(
                    content, m.Groups["paren"].Index, out var args, out var close))
                continue;

            var method = m.Groups["method"].Value;
            string token;
            // Text that follows the fragment as "+ tail": the owned thing of poss(expr) when it is not a literal.
            string? tail = null;
            // Single: true asked for the name of one item of a stack; the name replacer has the same option.
            var single = args.Any(a => a.Name == "Single" && a.Expression.Trim() == "true") ? ":single" : "";
            if (method == "t")
                token = "=object.the.name" + single + "=";
            else if (method == "an")
                token = "=object.a.name" + single + "=";
            else if (method is "does" or "Does")
            {
                // The first argument is the grammatical word represented by the token;
                // remaining obsolete flags only controlled the legacy string renderer.
                if (args.Count < 1 || !TryStringLit(args[0], out var word) ||
                    !IsSafeVerb(word))
                    continue;
                token = $"=object.{method}:{word}=";
            }
            else
            {
                // poss(string text, bool Definite = true) / Poss(...): "<the name>'s <text>" ("your <text>" for
                // the player). The obsolete message names the replacement: =GameObject.the.name's:withTitles=
                // followed by the text, =GameObject.a.name's:withTitles= for Definite: false.
                if (args.Count < 1 || args[0].Name is not (null or "text"))
                    continue;
                var definite = args.Count < 2 || args[1].Expression.Trim() != "false";
                var article = method == "Poss" ? (definite ? "The" : "A") : (definite ? "the" : "a");
                if (TryStringLit(args[0], out var word) && IsSafeVerb(word))
                {
                    if (method == "Poss")
                        continue; // Poss("word") + "…" belongs to FixPossConcat
                    token = $"=object.{article}.name's:withTitles= {word}";
                }
                else
                {
                    // poss(GameObject) is another overload with another replacer (=GameObject.poss#GameObject=).
                    // Without type information the text form is only written when the argument is plainly a
                    // string: "name's " + <a GameObject> would compile and print the object's debug name.
                    var owned = args[0].Expression.Trim();
                    if (!LooksLikeStringExpression(content, m.Index, owned))
                        continue;
                    token = $"=object.{article}.name's:withTitles= ";
                    tail = IsPrimaryExpression(owned) ? owned : "(" + owned + ")";
                }
            }

            var fragment = "\"" + token + "\".StartReplace().SetObject(" + recv + ").ToString()" +
                           (tail is null ? "" : " + " + tail);
            var end = close + 1;
            string replacement;
            if (m.Groups["nc"].Success)
            {
                // go?.t() gave null for a null object; SetObject(null) would not. Keep the null test, and take
                // the "?? fallback" along when the call is the whole left side of it.
                var fallback = "null";
                var q = SkipSpace(content, end);
                if (q + 1 < content.Length && content[q] == '?' && content[q + 1] == '?' &&
                    (q + 2 >= content.Length || content[q + 2] != '=') &&
                    IsCoalesceLeftBoundary(content, m.Index) &&
                    TryReadCoalesceRight(content, q + 2, out var rightEnd))
                {
                    fallback = content[(q + 2)..rightEnd].Trim();
                    end = rightEnd;
                }
                replacement = "(" + recv + " != null ? " + fragment + " : " + fallback + ")";
            }
            else if (tail is not null && IsFollowedByMemberAccess(content, end))
                replacement = "(" + fragment + ")";
            else
                replacement = fragment;

            sb.Append(content, last, m.Index - last);
            sb.Append(replacement);
            last = end;
            local++;
        }
        if (local == 0) return content;
        edits += local;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    // ---- Helpers for expressions the fixer has no type information about --------------------------------

    static readonly Regex StringMemberTail = new(
        @"\.(?:(?:Short|Base)?DisplayName\w*|DebugName|Blueprint|ToString\(\)|GetDisplayName\([^;]*\))$",
        RegexOptions.Compiled);

    /// <summary>
    /// True only when <paramref name="expr"/> is plainly a string: a literal, a concatenation with one, a
    /// display-name member, <c>string.X(...)</c>, or an identifier whose visible declaration says
    /// <c>string</c>. "Unknown" is false, so the caller leaves the site for a human.
    /// </summary>
    static bool LooksLikeStringExpression(string content, int useIndex, string expr)
    {
        expr = expr.Trim();
        if (expr.Length == 0 || expr is "null")
            return false;
        if (expr[0] == '"' || expr.StartsWith("$\"", StringComparison.Ordinal) ||
            expr.StartsWith("@\"", StringComparison.Ordinal) || expr.StartsWith("$@\"", StringComparison.Ordinal))
            return true;
        if (Regex.IsMatch(expr, @"^(?:string|String)\.\w+\("))
            return true;
        var parts = SplitTopLevel(expr, '+');
        if (parts.Count > 1)
            return parts.Any(p => p.Length > 0 && (p[0] == '"' || p.StartsWith("$\"", StringComparison.Ordinal)));
        if (Regex.IsMatch(expr, @"^[A-Za-z_]\w*$"))
            return IsDeclaredString(content, useIndex, expr);
        return Regex.IsMatch(expr, @"^[A-Za-z_][\w\.\(\)\[\]]*$") && StringMemberTail.IsMatch(expr);
    }

    /// <summary>
    /// The nearest declaration of <paramref name="name"/> before <paramref name="useIndex"/> is a
    /// <c>string</c> (parameter, local or field) and its scope is still open at the use.
    /// </summary>
    static bool IsDeclaredString(string content, int useIndex, string name)
    {
        var declaration = new Regex(
                @"(?<![\w.])(?<type>[A-Za-z_][\w.]*(?:<[^<>;(){}]*>)?(?:\[\])?\??)\s+" + Regex.Escape(name) +
                @"\b(?=\s*(?:[=,;)]|in\b))")
            .Matches(content[..useIndex]).Cast<Match>()
            .LastOrDefault(d => d.Groups["type"].Value is not ("return" or "new" or "in" or "is" or "as" or
                "out" or "ref" or "await" or "throw" or "case" or "else" or "yield" or "typeof" or "nameof"));
        if (declaration is null)
            return false;
        var type = declaration.Groups["type"].Value;
        if (type == "var")
        {
            var init = content[(declaration.Index + declaration.Length)..useIndex].TrimStart();
            if (!Regex.IsMatch(init, @"^=\s*\$?@?"""))
                return false;
        }
        else if (type is not ("string" or "String" or "System.String"))
            return false;

        // The declaration must still be in scope: no block that was open at the declaration closes before the use.
        var depth = 0;
        for (var i = declaration.Index; i < useIndex; i++)
        {
            var c = content[i];
            if (c is '"' or '\'')
            {
                i = CsText.SkipStringLite(content, i);
                continue;
            }
            if (c == '{') depth++;
            else if (c == '}' && --depth < 0) return false;
        }
        return true;
    }

    /// <summary>Split at <paramref name="separator"/> outside strings and brackets; parts are trimmed.</summary>
    static List<string> SplitTopLevel(string expr, char separator)
    {
        var parts = new List<string>();
        var depth = 0;
        var start = 0;
        for (var i = 0; i < expr.Length; i++)
        {
            var c = expr[i];
            if (c is '"' or '\'')
            {
                i = CsText.SkipStringLite(expr, i);
                continue;
            }
            if (c is '(' or '[' or '{') depth++;
            else if (c is ')' or ']' or '}') depth--;
            else if (c == separator && depth == 0)
            {
                parts.Add(expr[start..i].Trim());
                start = i + 1;
            }
        }
        parts.Add(expr[start..].Trim());
        return parts;
    }

    /// <summary>
    /// A name, member chain, call, indexer or single literal: something that can follow "+" without brackets.
    /// </summary>
    static bool IsPrimaryExpression(string expr)
    {
        expr = expr.Trim();
        if (expr.Length == 0) return false;
        if (expr[0] == '"')
            return CsText.SkipStringLite(expr, 0) == expr.Length - 1;
        var depth = 0;
        for (var i = 0; i < expr.Length; i++)
        {
            var c = expr[i];
            if (c is '"' or '\'')
            {
                i = CsText.SkipStringLite(expr, i);
                continue;
            }
            if (c is '(' or '[') depth++;
            else if (c is ')' or ']') depth--;
            else if (depth == 0 && !(char.IsLetterOrDigit(c) || c is '_' or '.'))
                return false;
        }
        return depth == 0;
    }

    static bool IsFollowedByMemberAccess(string content, int index)
    {
        var i = SkipSpace(content, index);
        if (i >= content.Length) return false;
        if (content[i] is '.' or '[') return true;
        return content[i] is '?' or '!' && i + 1 < content.Length && content[i + 1] is '.' or '[';
    }

    /// <summary>
    /// True when the expression starting at <paramref name="start"/> is the whole left operand of a following
    /// <c>??</c>: it opens an argument, an assignment, a return or a conditional arm. After a binary operator
    /// ("a" + go?.t() ?? "it") the left operand is the larger expression, and the fallback is left where it is.
    /// </summary>
    static bool IsCoalesceLeftBoundary(string content, int start)
    {
        var b = SkipSpaceBack(content, start - 1);
        if (b < 0) return true;
        var c = content[b];
        if (c is '(' or ',' or '[' or '{' or ';' or ':' or '?') return true;
        if (c == '=')
            return b == 0 || content[b - 1] is not ('=' or '!' or '<' or '>');
        if (c == '>')
            return b > 0 && content[b - 1] == '='; // => expression body or lambda
        return b >= 5 && string.CompareOrdinal(content, b - 5, "return", 0, 6) == 0 &&
               (b == 5 || !IsIdentChar(content[b - 6]));
    }

    /// <summary>
    /// End (exclusive) of the right operand of <c>??</c> starting at <paramref name="start"/>: up to the
    /// closing bracket, comma or semicolon of the enclosing expression. False when a conditional operator
    /// follows, because the operand would then be only part of what "??" applies to.
    /// </summary>
    static bool TryReadCoalesceRight(string content, int start, out int end)
    {
        end = -1;
        var depth = 0;
        for (var i = start; i < content.Length; i++)
        {
            var c = content[i];
            if (c is '"' or '\'')
            {
                i = CsText.SkipStringLite(content, i);
                continue;
            }
            if (c is '(' or '[' or '{')
            {
                depth++;
                continue;
            }
            if (c is ')' or ']' or '}')
            {
                if (depth-- > 0) continue;
                end = i;
                break;
            }
            if (depth > 0) continue;
            if (c is ',' or ';')
            {
                end = i;
                break;
            }
            if (c == ':') return false;
            if (c == '?')
            {
                var next = i + 1 < content.Length ? content[i + 1] : '\0';
                if (next == '?') { i++; continue; }      // a ?? b ?? c is right-associative
                if (next is '.' or '[') continue;        // null-conditional access inside the operand
                return false;                            // conditional operator
            }
        }
        return end > start && content[start..end].Trim().Length > 0;
    }

    static string FixMakeTitleCase(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var local = 0;
        foreach (Match m in MakeTitleCaseCall.Matches(content))
        {
            if (m.Index < last || HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            if (!CallArgParser.TryParseArgumentList(
                    content, m.Groups["paren"].Index, out var args, out var close) ||
                args.Count != 1 || string.IsNullOrWhiteSpace(args[0].Expression))
                continue;
            sb.Append(content, last, m.Index - last);
            sb.Append("\"=text|title=\".StartReplace().SetArgument(\"text\", ")
                .Append(args[0].Expression.Trim()).Append(").ToString()");
            last = close + 1;
            local++;
        }
        if (local == 0) return content;
        edits += local;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static string FixGetLiquidName(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var local = 0;
        foreach (Match m in GetLiquidNameCall.Matches(content))
        {
            if (m.Index < last || HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            var recv = m.Groups["recv"].Value;
            if (!IsSafeReceiver(recv) ||
                !CallArgParser.TryParseArgumentList(
                    content, m.Groups["paren"].Index, out var args, out var close) ||
                args.Count != 0)
                continue;
            sb.Append(content, last, m.Index - last);
            sb.Append("\"=LiquidVolume.liquid.name=\".StartReplace().SetArgument(\"LiquidVolume\", ")
                .Append(recv).Append(").ToString()");
            last = close + 1;
            local++;
        }
        if (local == 0) return content;
        edits += local;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static string FixAnLambdas(string content, ref int edits)
    {
        var local = 0;
        var next = AnLambda.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                return m.Value;
            local++;
            var x = m.Groups["x"].Value;
            return $"({x} => \"=object.a.name=\".StartReplace().SetObject({x}).ToString())";
        });
        edits += local;
        return next;
    }

    // A file with its own DidX(...) helper: an unqualified DidX( there is that helper (or its declaration),
    // not IComponent<GameObject>.DidX. Calls through a receiver (part.DidX(...)) are still the game's method.
    static readonly Regex OwnDidXDeclaration = new(
        @"\b(?:void|bool|string|int)\s+DidX\s*\(",
        RegexOptions.Compiled);

    /// <summary>
    /// <c>DidX(Verb, Extra, EndMark, SubjectOverride, Color, ColorAsGoodFor, ColorAsBadFor, UseFullNames,
    /// IndefiniteSubject, SubjectPossessedBy, Source, DescribeSubjectDirection, DescribeSubjectDirectionLate,
    /// AlwaysVisible, FromDialog, UsePopup, UseVisibilityOf, ExpectMessage)</c>, positional or named, to
    /// <c>"=subject.Does:verb= extra.".StartReplace().SetSubject(basis).EmitMessage(...)</c>.
    /// The old method wrote <c>EndMark ?? "."</c>, put Extra after a space, and ignored the colour targets
    /// when an explicit Color was given; the rewrite keeps all three.
    /// </summary>
    static string FixSimpleDidX(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;
        var declaresOwnDidX = OwnDidXDeclaration.IsMatch(content);

        foreach (Match m in DidXCall.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;

            var open = m.Groups["paren"].Index;
            if (!CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Count == 0)
                continue;

            var identIndex = CallIdentIndex(m, "DidX");
            var replaceStart = Math.Min(m.Index, DottedReceiverStart(content, identIndex));
            var receiverChain = ReceiverChain(content, replaceStart, identIndex);
            if (declaresOwnDidX && receiverChain is null or "this" or "base")
                continue;

            string verb;
            string? verbExpr = null;
            string? explicitSubject = null;
            if (!TryStringValue(content, args[0], m.Index, out verb))
            {
                var first = args[0].Name is null or "Verb" ? args[0].Expression.Trim() : "";
                var isVerb = Regex.Match(first,
                    @"^(?<recv>(?:this\.)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.Is$");
                if (isVerb.Success)
                {
                    explicitSubject = isVerb.Groups["recv"].Value;
                    verb = "are";
                }
                else if (Regex.IsMatch(first, @"^[A-Za-z_]\w*$") && IsDeclaredString(content, m.Index, first))
                    verbExpr = first; // a verb only known at run time: the template is put together around it
                else
                    continue;
            }
            if (verbExpr is null && !IsSafeVerb(verb))
                continue;

            string? extra = null;
            string? extraExpr = null;
            string? endMark = null;
            var fromDialog = (bool?)null;
            var usePopup = false;
            var alwaysVisible = false;
            string? colorGood = null;
            string? colorBad = null;
            char? color = null;
            var ok = true;
            var positionalSeen = 0;

            foreach (var a in args)
            {
                var expr = a.Expression.Trim();
                if (a.Name is null)
                {
                    positionalSeen++;
                    switch (positionalSeen)
                    {
                        case 1: // Verb
                            break;
                        case 2: // Extra
                            if (TryStringValue(content, a, m.Index, out var ex))
                                extra = ex;
                            else if (expr != "null")
                                extraExpr = expr;
                            break;
                        case 3: // EndMark
                            if (expr == "null")
                                break;
                            if (TryStringValue(content, a, m.Index, out var em) && em.Length <= 3)
                                endMark = em;
                            else
                                ok = false;
                            break;
                        case 4: // SubjectOverride (a string that replaces the subject's name: no template for it)
                        case 5: // Color
                            if (expr == "null")
                                break;
                            if (TryStringValue(content, a, m.Index, out var colorText) &&
                                (colorText.Length == 0 || TryColorChar(colorText, out _)))
                            {
                                if (TryColorChar(colorText, out var colorChar))
                                    color ??= colorChar;
                            }
                            else
                                ok = false;
                            break;
                        case 6: // ColorAsGoodFor
                            if (expr != "null") colorGood = expr;
                            break;
                        case 7: // ColorAsBadFor
                            if (expr != "null") colorBad = expr;
                            break;
                        case 14: // AlwaysVisible
                        case 15: // FromDialog
                        case 16: // UsePopup
                            if (expr is not ("true" or "false"))
                                ok = false;
                            else if (expr == "true")
                            {
                                if (positionalSeen == 14) alwaysVisible = true;
                                else if (positionalSeen == 15) fromDialog = true;
                                else usePopup = true;
                            }
                            break;
                        default:
                            // UseFullNames, IndefiniteSubject, SubjectPossessedBy, Source, the direction flags,
                            // UseVisibilityOf, ExpectMessage: only their defaults (or the basis object itself)
                            // can be dropped. Anything else changes the sentence, so the call is left alone.
                            if (!IsIgnorableDidXPositional(expr))
                                ok = false;
                            break;
                    }
                    if (!ok) break;
                    continue;
                }

                switch (a.Name)
                {
                    case "Verb":
                        if (verbExpr is null && explicitSubject is null &&
                            (!TryStringValue(content, a, m.Index, out verb) || !IsSafeVerb(verb))) ok = false;
                        break;
                    case "Extra":
                        if (TryStringValue(content, a, m.Index, out var namedExtra))
                            extra = namedExtra;
                        else if (expr != "null")
                            extraExpr = expr;
                        break;
                    case "EndMark":
                        if (expr == "null")
                            break;
                        if (TryStringValue(content, a, m.Index, out var namedMark) && namedMark.Length <= 3)
                            endMark = namedMark;
                        else
                            ok = false;
                        break;
                    case "Color":
                        if (expr == "null")
                            break;
                        if (TryStringValue(content, a, m.Index, out var namedColor) &&
                            TryColorChar(namedColor, out var namedColorChar))
                            color ??= namedColorChar;
                        else
                            ok = false;
                        break;
                    case "FromDialog":
                        if (expr is "true" or "false")
                            fromDialog = expr == "true";
                        else ok = false;
                        break;
                    case "UsePopup":
                    case "AlwaysVisible":
                        if (expr is not ("true" or "false"))
                            ok = false;
                        else if (expr == "true")
                        {
                            if (a.Name == "UsePopup") usePopup = true;
                            else alwaysVisible = true;
                        }
                        break;
                    case "ColorAsGoodFor":
                        if (expr != "null") colorGood = expr;
                        break;
                    case "ColorAsBadFor":
                        if (expr != "null") colorBad = expr;
                        break;
                    case "UseFullNames":
                    case "IndefiniteSubject":
                    case "DescribeSubjectDirection":
                    case "DescribeSubjectDirectionLate":
                    case "SubjectPossessedBy":
                    case "PossessiveObject":
                        break;
                    default:
                        ok = false;
                        break;
                }
                if (!ok) break;
            }

            if (!ok) continue;

            var subject = explicitSubject ?? InferDidXSubject(content, m.Index, receiverChain);
            var mark = endMark ?? ".";
            if (string.IsNullOrEmpty(extra)) extra = null;
            // Old AppendWithSpaceIfNeeded: no space in front of an Extra that opens with , ; or .
            var gap = extra is not null && extra[0] is ',' or ';' or '.' ? "" : " ";

            string chain;
            if (verbExpr is null)
            {
                var template = extra is not null
                    ? $"=subject.Does:{verb}={gap}{extra}{mark}"
                    : extraExpr is not null
                        ? $"=subject.Does:{verb}= =extra={mark}"
                        : $"=subject.Does:{verb}={mark}";
                chain = "\"" + template + "\".StartReplace().SetSubject(" + subject + ")";
                if (extraExpr is not null)
                    chain += ".SetArgument(\"extra\", " + extraExpr + ")";
            }
            else
            {
                string built;
                if (extraExpr is null)
                    built = "\"=subject.Does:\" + " + verbExpr + " + \"=" + (extra is null ? "" : gap + extra) + mark + "\"";
                else if (Regex.IsMatch(extraExpr, @"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$"))
                    // A name can be read twice: leave the space out when there is nothing to say, as the old call did.
                    built = "\"=subject.Does:\" + " + verbExpr + " + \"=\" + (string.IsNullOrEmpty(" + extraExpr +
                            ") ? \"\" : \" \" + " + extraExpr + ") + \"" + mark + "\"";
                else
                    built = "\"=subject.Does:\" + " + verbExpr + " + \"= \" + (" + extraExpr + ") + \"" + mark + "\"";
                chain = "(" + built + ").StartReplace().SetSubject(" + subject + ")";
            }

            var emitParts = new List<string>();
            if (color is char colorValue)
                emitParts.Add("'" + EscapeCharLiteral(colorValue) + "'");
            if (fromDialog is bool fd)
                emitParts.Add($"FromDialog: {(fd ? "true" : "false")}");
            if (usePopup)
                emitParts.Add("UsePopup: true");
            if (alwaysVisible)
                emitParts.Add("AlwaysVisible: true");
            // With an explicit Color the old method passed no colour target on.
            if (color is null && !string.IsNullOrEmpty(colorGood))
                emitParts.Add($"ColorAsGoodFor: {colorGood}");
            if (color is null && !string.IsNullOrEmpty(colorBad))
                emitParts.Add($"ColorAsBadFor: {colorBad}");
            var emit = emitParts.Count == 0
                ? "EmitMessage()"
                : $"EmitMessage({string.Join(", ", emitParts)})";

            sb.Append(content, last, replaceStart - last);
            sb.Append(chain).Append('.').Append(emit);
            last = close + 1;
            localEdits++;
        }

        if (localEdits == 0)
            return content;

        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static string InferDidXSubject(string content, int index, string? receiverChain = null)
    {
        var fromRecv = SubjectFromReceiver(receiverChain);
        if (!string.IsNullOrEmpty(fromRecv))
            return fromRecv;
        var start = Math.Max(0, index - 500);
        var window = content[start..index];
        if (Regex.IsMatch(window, @"\b(?:Apply|Remove)\s*\(\s*GameObject\s+Object\b"))
            return "Object";
        foreach (Match classMatch in Regex.Matches(content[..index],
                     @"\bclass\s+[A-Za-z_]\w*\s*:\s*(?<bases>[^\{]+)\{"))
        {
            if (!Regex.IsMatch(classMatch.Groups["bases"].Value, @"\bEffect\b"))
                continue;
            var open = classMatch.Index + classMatch.Length - 1;
            if (CsText.TryFindMatchingBrace(content, open, out var close) && close >= index)
                return "Object";
        }
        return "ParentObject";
    }

    static string FixEffectParentObjectSubjects(string content, ref int edits)
    {
        var working = content;
        var classes = Regex.Matches(content,
                @"\bclass\s+[A-Za-z_]\w*\s*:\s*(?<bases>[^\{]+)\{")
            .Cast<Match>()
            .Reverse();
        foreach (var classMatch in classes)
        {
            if (!Regex.IsMatch(classMatch.Groups["bases"].Value, @"\bEffect\b"))
                continue;
            var open = classMatch.Index + classMatch.Length - 1;
            if (!CsText.TryFindMatchingBrace(working, open, out var close))
                continue;
            var body = working[(open + 1)..close];
            if (Regex.IsMatch(body, @"\bGameObject\s+ParentObject\b"))
                continue;
            var count = 0;
            var repaired = Regex.Replace(body, @"\.SetSubject\(\s*ParentObject\s*\)", m =>
            {
                if (HitFilter.IsInsideComment(body, m.Index) ||
                    HitFilter.IsInsideStringLiteral(body, m.Index))
                    return m.Value;
                count++;
                return ".SetSubject(Object)";
            });
            if (count == 0)
                continue;
            working = working[..(open + 1)] + repaired + working[close..];
            edits += count;
        }
        return working;
    }

    static readonly HashSet<string> ComponentReceiverLeaves = new(StringComparer.Ordinal)
    {
        "Physics", "pPhysics", "Brain", "pBrain", "Body", "Render",
        "Inventory", "LiquidVolume", "Description",
    };

    /// <summary>
    /// <c>ParentObject.Physics.DidX</c> messages as ParentObject; <c>this</c>/<c>base</c> fall
    /// through to the Apply/Remove heuristic.
    /// </summary>
    static string? SubjectFromReceiver(string? chain)
    {
        if (string.IsNullOrEmpty(chain) || chain is "this" or "base")
            return null;
        var parts = chain.Split('.');
        var offObject = false;
        while (parts.Length >= 2 && ComponentReceiverLeaves.Contains(parts[^1]))
        {
            parts = parts[..^1];
            offObject = true;
        }
        var subject = string.Join(".", parts);
        if (!IsSafeReceiver(subject) || subject is "this" or "base")
            return null;
        // DidX exists on IComponent<GameObject> only. A receiver that is not a part read off an object
        // (who.Physics) is therefore itself a part or an effect, and the message is about the object it
        // sits on: GetBasisGameObject() is ParentObject for a part and Object for an effect.
        return offObject ? subject : subject + ".GetBasisGameObject()";
    }

    static bool IsIdentChar(char c) => char.IsLetterOrDigit(c) || c == '_';

    /// <summary>
    /// Walk left from the DidX/XDidY identifier over <c>.ident</c> so the replace span
    /// includes the receiver (<c>ParentObject.Physics.DidX</c>, <c>Messaging.XDidY</c>).
    /// </summary>
    static int DottedReceiverStart(string content, int identIndex)
    {
        var i = identIndex;
        while (true)
        {
            var j = i;
            while (j > 0 && char.IsWhiteSpace(content[j - 1])) j--;
            if (j < 2 || content[j - 1] != '.')
                return i;
            var k = j - 1;
            while (k > 0 && char.IsWhiteSpace(content[k - 1])) k--;
            if (k == 0 || !IsIdentChar(content[k - 1]))
                return i;
            k--;
            while (k > 0 && IsIdentChar(content[k - 1]))
                k--;
            i = k;
        }
    }

    static int CallIdentIndex(Match m, string ident)
    {
        var rel = m.Value.LastIndexOf(ident, StringComparison.Ordinal);
        return rel < 0 ? m.Index : m.Index + rel;
    }

    static int ReplaceStartForCall(string content, Match m, string ident)
    {
        var identIndex = CallIdentIndex(m, ident);
        return Math.Min(m.Index, DottedReceiverStart(content, identIndex));
    }

    static string? ReceiverChain(string content, int replaceStart, int identIndex)
    {
        if (identIndex <= replaceStart) return null;
        var chain = content[replaceStart..identIndex].Trim().TrimEnd('.');
        return string.IsNullOrEmpty(chain) ? null : chain;
    }

    static string FixPossConcat(string content, ref int edits)
    {
        var local = 0;
        var next = PossConcat.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                return m.Value;

            var recv = m.Groups["recv"].Value;
            var word = m.Groups["word"].Value;
            var rest = m.Groups["rest"].Value;
            if (!IsSafeReceiver(recv) || !IsSafeToken(word))
                return m.Value;

            local++;
            // Poss(...) is the capitalised form ("The snapjaw's flesh"); the replacer keeps that with a capital P.
            return $"\"=subject.Poss:{word}={rest}\".StartReplace().SetSubject({recv}).ToString()";
        });
        edits += local;
        return next;
    }

    static string FixSimpleXDidY(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;

        foreach (Match m in XDidYCall.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;

            var open = m.Groups["paren"].Index;
            if (!CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Count < 2)
                continue;

            // XDidY(who, verb, extra?, …) or the same overload with out-of-order
            // named Actor:/Verb: arguments (used by WM Extended Mutations).
            var actorIndex = args.FindIndex(a => a.Name == "Actor");
            var verbIndex = args.FindIndex(a => a.Name == "Verb");
            var namedCore = actorIndex >= 0 || verbIndex >= 0;
            if (namedCore && (actorIndex < 0 || verbIndex < 0))
                continue;

            var whoArg = namedCore ? args[actorIndex] : args[0];
            var verbArg = namedCore ? args[verbIndex] : args[1];
            var who = whoArg.Expression.Trim();
            if (!IsSafeReceiver(who) ||
                !TryStringValue(content, verbArg, m.Index, out var verb) ||
                !IsSafeVerb(verb))
                continue;

            string? extraLit = null;
            string? extraExpr = null;
            string endMark = "";
            // Messaging.XDidY writes EndMark ?? ".": a call without an end mark still ends in a full stop.
            var endMarkGiven = false;
            bool? fromDialog = null;
            string? colorGood = null;
            string? colorBad = null;
            char? color = null;
            var ok = true;
            for (var i = namedCore ? 0 : 2; i < args.Count; i++)
            {
                var a = args[i];
                if (namedCore && a.Name is "Actor" or "Verb")
                    continue;
                if (a.Name == "Extra")
                {
                    if (a.Expression.Trim() == "null")
                        continue;
                    if (TryStringValue(content, a, m.Index, out var extra))
                        extraLit = extra;
                    else
                        extraExpr = a.Expression.Trim();
                    continue;
                }
                if (a.Name == "EndMark")
                {
                    if (a.Expression.Trim() == "null")
                        continue;
                    if (!TryStringValue(content, a, m.Index, out endMark) ||
                        endMark.Length > 3 || !IsPunctuationEndMark(endMark))
                        ok = false;
                    if (!ok) break;
                    endMarkGiven = true;
                    continue;
                }
                if (a.Name is "ColorAsBadFor" or "ColorAsGoodFor")
                {
                    if (a.Name == "ColorAsBadFor")
                        colorBad = a.Expression.Trim();
                    else
                        colorGood = a.Expression.Trim();
                    continue;
                }
                if (a.Name is "FromDialog")
                {
                    if (a.Expression.Trim() is not ("true" or "false"))
                    {
                        ok = false;
                        break;
                    }
                    fromDialog = a.Expression.Trim() == "true";
                    continue;
                }
                if (a.Name is "UsePopup" or "AlwaysVisible" or "UseFullNames" or
                    "IndefiniteSubject" or "DescribeSubjectDirection" or
                    "DescribeSubjectDirectionLate" or "SubjectPossessedBy")
                {
                    continue;
                }
                if (a.Name is not null)
                {
                    ok = false;
                    break;
                }
                var expr = a.Expression.Trim();
                if (expr is "null")
                    continue;
                if (i == 2)
                {
                    if (TryStringValue(content, a, m.Index, out var extra))
                        extraLit = extra;
                    else
                        extraExpr = expr;
                    continue;
                }
                if (i == 3 && TryStringValue(content, a, m.Index, out var mark) &&
                    mark.Length <= 3 && IsPunctuationEndMark(mark))
                {
                    endMark = mark;
                    endMarkGiven = true;
                    continue;
                }
                if (i is 4 or 5 && TryStringValue(content, a, m.Index, out var colorText) &&
                    (colorText.Length == 0 || TryColorChar(colorText, out _)))
                {
                    if (TryColorChar(colorText, out var colorChar))
                        color ??= colorChar;
                    continue;
                }
                if (colorBad is null && i >= 5 && IsSafeReceiver(expr))
                {
                    colorBad = expr;
                    continue;
                }
                ok = false;
                break;
            }
            if (!ok) continue;

            if (!endMarkGiven)
                endMark = ".";
            string template;
            var extraArg = "";
            if (extraLit is not null)
                template = $"=subject.Does:{verb}= {extraLit}{endMark}";
            else if (extraExpr is not null)
            {
                template = $"=subject.Does:{verb}= =extra={endMark}";
                extraArg = extraExpr;
            }
            else
                template = $"=subject.Does:{verb}={endMark}";

            var emitParts = new List<string>();
            if (color is char colorValue)
                emitParts.Add("'" + EscapeCharLiteral(colorValue) + "'");
            if (fromDialog is bool fd)
                emitParts.Add($"FromDialog: {(fd ? "true" : "false")}");
            if (colorGood is not null)
                emitParts.Add("ColorAsGoodFor: " + colorGood);
            if (colorBad is not null)
                emitParts.Add("ColorAsBadFor: " + colorBad);
            var emit = emitParts.Count == 0
                ? "EmitMessage()"
                : "EmitMessage(" + string.Join(", ", emitParts) + ")";
            var chain = $"\"{template}\".StartReplace().SetSubject({who})";
            if (extraArg.Length > 0)
                chain += $".SetArgument(\"extra\", {extraArg})";
            chain += "." + emit;

            var replaceStart = ReplaceStartForCall(content, m, "XDidY");
            sb.Append(content, last, replaceStart - last);
            sb.Append(chain);
            last = close + 1;
            localEdits++;
        }

        if (localEdits == 0)
            return content;

        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static string FixTheShortNameConcat(string content, ref int edits)
    {
        var local = 0;
        var next = TheShortNameConcat.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index))
                return m.Value;
            var recv = m.Groups["recv"].Value;
            if (!IsSafeReceiver(recv))
                return m.Value;
            local++;
            var pre = m.Groups["pre"].Value;
            var post = m.Groups["post"].Value;
            var token = TheNameToken(m.Groups["art"].Value, m.Groups["single"].Success);
            return $"\"{pre}{token}{post}\".StartReplace().SetObject({recv}).ToString()";
        });
        edits += local;
        return next;
    }

    static string FixTheShortNameMid(string content, ref int edits)
    {
        var local = 0;
        var next = TheShortNameMid.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                return m.Value;
            var recv = m.Groups["recv"].Value;
            if (!IsSafeReceiver(recv))
                return m.Value;
            // Skip if already inside a StartReplace chain we produced
            var before = content[Math.Max(0, m.Index - 40)..m.Index];
            if (before.Contains("StartReplace", StringComparison.Ordinal))
                return m.Value;
            local++;
            var token = TheNameToken(m.Groups["art"].Value, m.Groups["single"].Success);
            return $"\"{token}\".StartReplace().SetObject({recv}).ToString()";
        });
        edits += local;
        return next;
    }

    static string FixSimpleXDidYToZ(string content, ref int edits)
    {
        var callRx = new Regex(
            @"(?:IComponent\s*<\s*GameObject\s*>\s*\.)?XDidYToZ\s*(?<paren>\()",
            RegexOptions.Compiled);
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;

        foreach (Match m in callRx.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;

            var open = m.Groups["paren"].Index;
            if (!CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Count < 4)
                continue;

            var who = args[0].Expression.Trim();
            var obj = args[3].Expression.Trim();
            if (!IsSafeReceiver(who) || !IsSafeReceiver(obj) ||
                !TryStringValue(content, args[1], m.Index, out var verb) || !IsSafeVerb(verb))
                continue;

            var prep = "";
            if (args[2].Expression.Trim() != "null" &&
                (!TryStringValue(content, args[2], m.Index, out prep) || prep.Length > 40))
                continue;

            string extra = "";
            string? extraExpr = null;
            string endMark = "";
            // Messaging.XDidYToZ writes EndMark ?? "." as well.
            var endMarkGiven = false;
            string? colorGood = null;
            string? colorBad = null;
            var fromDialog = false;
            var ok = true;
            for (var i = 4; i < args.Count; i++)
            {
                var a = args[i];
                if (a.Name is not null)
                {
                    switch (a.Name)
                    {
                        case "ColorAsGoodFor": colorGood = a.Expression.Trim(); break;
                        case "ColorAsBadFor": colorBad = a.Expression.Trim(); break;
                        case "FromDialog": fromDialog = a.Expression.Trim() == "true"; break;
                        case "PossessiveObject":
                        case "UseFullNames":
                        case "IndefiniteSubject":
                        case "DescribeSubjectDirection":
                        case "DescribeSubjectDirectionLate":
                        case "AlwaysVisible":
                        case "SubjectPossessedBy":
                            break;
                        default: ok = false; break;
                    }
                    if (!ok) break;
                    continue;
                }
                var expr = a.Expression.Trim();
                if (expr is "null" or "true" or "false" || IsSafeReceiver(expr)) continue;
                if (TryStringValue(content, a, m.Index, out var lit))
                {
                    if (lit.Length <= 3 && IsPunctuationEndMark(lit) && !endMarkGiven)
                    {
                        endMark = lit;
                        endMarkGiven = true;
                        continue;
                    }
                    if (extra.Length == 0)
                    {
                        extra = " " + lit;
                        continue;
                    }
                }
                if (extra.Length == 0 && extraExpr is null)
                    extraExpr = expr;
                else
                    ok = false;
                if (!ok) break;
            }
            if (!ok) continue;

            var template = $"=subject.Does:{verb}=";
            if (prep.Length > 0) template += " " + prep;
            template += " =object.the.name=" + extra;
            if (extraExpr is not null) template += " =extra=";
            template += endMarkGiven ? endMark : ".";
            var replaceStart = ReplaceStartForCall(content, m, "XDidYToZ");
            sb.Append(content, last, replaceStart - last);
            sb.Append('"').Append(template).Append("\".StartReplace().SetSubject(")
                .Append(who).Append(").SetObject(").Append(obj).Append(')');
            if (extraExpr is not null)
                sb.Append(".SetArgument(\"extra\", ").Append(extraExpr).Append(')');
            var emitArgs = new List<string>();
            if (fromDialog) emitArgs.Add("FromDialog: true");
            if (colorGood is not null) emitArgs.Add("ColorAsGoodFor: " + colorGood);
            if (colorBad is not null) emitArgs.Add("ColorAsBadFor: " + colorBad);
            sb.Append(emitArgs.Count == 0
                ? ".EmitMessage()"
                : ".EmitMessage(" + string.Join(", ", emitArgs) + ")");
            last = close + 1;
            localEdits++;
        }

        if (localEdits == 0)
            return content;
        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static string FixGetVerb(string content, ref int edits)
    {
        var rx = new Regex(
            @"(?<recv>(?:this\.)?\w+(?:\.\w+)*)\.GetVerb\s*(?<paren>\()",
            RegexOptions.Compiled);
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;
        foreach (Match m in rx.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            var recv = m.Groups["recv"].Value;
            if (!IsSafeReceiver(recv)) continue;
            var open = m.Groups["paren"].Index;
            if (!CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Count == 0 || !TryStringLit(args[0], out var verb) || !IsSafeToken(verb))
                continue;
            sb.Append(content, last, m.Index - last);
            sb.Append("\"=object.verb:").Append(verb).Append("=\".StartReplace().SetObject(")
                .Append(recv).Append(").ToString()");
            last = close + 1;
            localEdits++;
        }
        if (localEdits == 0) return content;
        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static string FixInitLowerIfArticle(string content, ref int edits)
    {
        var rx = new Regex(
            @"Grammar\.InitLowerIfArticle\s*(?<paren>\()",
            RegexOptions.Compiled);
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;
        foreach (Match m in rx.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            var open = m.Groups["paren"].Index;
            if (!CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Count != 1) continue;
            var expr = args[0].Expression.Trim();
            if (string.IsNullOrEmpty(expr)) continue;
            sb.Append(content, last, m.Index - last);
            sb.Append("\"=text|initLowerIfArticle=\".StartReplace().SetArgument(\"text\", ")
                .Append(expr).Append(").ToString()");
            last = close + 1;
            localEdits++;
        }
        if (localEdits == 0) return content;
        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    static readonly Regex PronounProp = new(
        @"(?<recv>(?:this|[A-Za-z_]\w*)(?:\.[A-Za-z_]\w*)*(?:\[[^\]\r\n]+\])?)\.(?<prop>a|A|the|The|its|Its|it|It|itself|Itself|them|Them|itis|Itis|Is)\b(?!\s*\()",
        RegexOptions.Compiled);

    // Prior Apply bug: XRL.The (static) → "=object.The=".StartReplace().SetObject(XRL).ToString()
    static readonly Regex MangledXrlThe = new(
        @"""=object\.The=""\.StartReplace\(\)\.SetObject\(XRL\)\.ToString\(\)",
        RegexOptions.Compiled);

    static string RepairMangledXrlThe(string content, ref int edits)
    {
        var local = 0;
        var next = MangledXrlThe.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index))
                return m.Value;
            local++;
            return "XRL.The";
        });
        edits += local;
        return next;
    }

    static string FixPronounProperties(string content, ref int edits)
    {
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;
        foreach (Match m in PronounProp.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            var recv = m.Groups["recv"].Value;
            var prop = m.Groups["prop"].Value;
            if (!IsSafeReceiver(recv)) continue;
            if (HitFilter.IsPronounEnumName(recv)) continue;
            if (HitFilter.IsCaseLabelOrAssignment(content, m.Index, m.Index + m.Length) &&
                !IsTernaryArm(content, m.Index, m.Index + m.Length))
                continue;
            // Match obsolete_api_dump GameObject.The/the searchPattern (?![.=:#]):
            // XRL.The.Game / XRL.The.Player are the static helper, not article props.
            if (IsContinuedMemberAccessOrGameText(content, m.Index + m.Length))
                continue;
            // FQN namespace receiver — never a GameObject holding .The/.the articles.
            if ((prop is "The" or "the") && recv is "XRL")
                continue;
            if (prop == "Is" && !LooksLikeGameObjectRecv(recv))
                continue;
            // There is no type information here. ".a" is also a colour's alpha (px[i].a <= 0.05f, c.a = sp[i].a),
            // and rewriting that produced a string where a float was needed. An article is only ever glued onto
            // text, so "a"/"A" must sit next to a string literal or the same object's name; every pronoun is
            // skipped where the code around it is arithmetic or a comparison.
            if (IsNumericContext(content, m.Index, m.Index + m.Length))
                continue;
            if (prop is "a" or "A" && !IsGluedToText(content, m.Index, m.Index + m.Length, recv))
                continue;
            var token = PronounToken(prop);
            if (token is null) continue;
            sb.Append(content, last, m.Index - last);
            sb.Append('"').Append(token).Append("\".StartReplace().SetObject(")
                .Append(recv).Append(").ToString()");
            last = m.Index + m.Length;
            localEdits++;
        }
        if (localEdits == 0) return content;
        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }

    /// <summary>
    /// True when the match is followed by <c>.</c>/<c>=</c>/<c>:</c>/<c>#</c> — same
    /// exclusions as dump patterns for GameObject article properties.
    /// </summary>
    static bool IsContinuedMemberAccessOrGameText(string content, int afterMatch)
    {
        if (afterMatch < 0 || afterMatch >= content.Length) return false;
        return content[afterMatch] is '.' or '=' or ':' or '#';
    }

    static int SkipSpaceBack(string content, int index)
    {
        while (index >= 0 && char.IsWhiteSpace(content[index])) index--;
        return index;
    }

    static int SkipSpace(string content, int index)
    {
        while (index < content.Length && char.IsWhiteSpace(content[index])) index++;
        return index;
    }

    /// <summary>True when the expression is an operand of arithmetic or a comparison (so it is a number, not text).</summary>
    static bool IsNumericContext(string content, int start, int end)
    {
        var after = SkipSpace(content, end);
        if (after < content.Length)
        {
            var c = content[after];
            if (c is '<' or '>' or '*' or '/' or '%' or '-') return true;
            if (c is '=' or '!' && after + 1 < content.Length && content[after + 1] == '=')
            {
                // == / != against a number or another member: not text. Against a string literal it is text.
                var rhs = SkipSpace(content, after + 2);
                if (rhs < content.Length && content[rhs] != '"') return true;
            }
        }
        var before = SkipSpaceBack(content, start - 1);
        if (before < 0) return false;
        // "=>" is a lambda or expression-body arrow, not a comparison.
        if (content[before] == '>' && before > 0 && content[before - 1] == '=') return false;
        return content[before] is '*' or '/' or '%' or '-' or '<' or '>';
    }

    /// <summary>
    /// True when the expression is concatenated with a string literal on either side, or followed by
    /// "+ recv.Something" on the same object (go.a + go.ShortDisplayName).
    /// </summary>
    static bool IsGluedToText(string content, int start, int end, string recv)
    {
        var after = SkipSpace(content, end);
        if (after < content.Length && content[after] == '+' &&
            (after + 1 >= content.Length || content[after + 1] is not ('+' or '=')))
        {
            var rhs = SkipSpace(content, after + 1);
            if (rhs < content.Length && content[rhs] == '"') return true;
            if (string.CompareOrdinal(content, rhs, recv + ".", 0, recv.Length + 1) == 0) return true;
        }
        var before = SkipSpaceBack(content, start - 1);
        if (before > 0 && content[before] == '+' && content[before - 1] != '+')
        {
            var lhs = SkipSpaceBack(content, before - 1);
            if (lhs >= 0 && content[lhs] == '"') return true;
        }
        // An interpolation hole: $"... {go.a}{go.ShortDisplayName} ..."
        return before >= 0 && content[before] == '{' && after < content.Length && content[after] == '}';
    }

    static bool IsTernaryArm(string content, int expressionStart, int expressionEnd)
    {
        var after = expressionEnd;
        while (after < content.Length && char.IsWhiteSpace(content[after])) after++;
        if (after >= content.Length || content[after] != ':') return false;
        var lineStart = content.LastIndexOf('\n', Math.Max(0, expressionStart - 1));
        return content.IndexOf('?', lineStart + 1, expressionStart - lineStart - 1) >= 0;
    }

    static string? PronounToken(string prop) => prop switch
    {
        "a" => "=object.a=",
        "A" => "=object.A=",
        "the" => "=object.the=",
        "The" => "=object.The=",
        "its" => "=object.its=",
        "Its" => "=object.Its=",
        "it" => "=object.they=",
        "It" => "=object.They=",
        "itself" => "=object.itself=",
        "Itself" => "=object.itself=",
        "them" => "=object.them=",
        "Them" => "=object.Them=",
        "itis" => "=object.itis=",
        "Itis" => "=object.Itis=",
        "Is" => "=object.verb:are=",
        _ => null,
    };

    static bool LooksLikeGameObjectRecv(string recv)
    {
        var leaf = recv.Contains('.') ? recv[(recv.LastIndexOf('.') + 1)..] : recv;
        return leaf is "ParentObject" or "Object" or "GO" or "gameObject" or "GameObject"
            or "Actor" or "Target" or "who" or "Subject" or "Defender" or "Attacker"
            or "E.Object" or "item" or "Item";
    }

    static bool IsPunctuationEndMark(string lit) =>
        lit is "!" or "." or "?" or "…" or "!." or "..." or "";

    static string FixPossInConcat(string content, ref int edits)
    {
        var local = 0;
        var next = PossInConcat.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index))
                return m.Value;
            var recv = m.Groups["recv"].Value;
            var word = m.Groups["word"].Value;
            if (!IsSafeReceiver(recv) || !IsSafeToken(word))
                return m.Value;
            // Avoid double-fixing sites already handled by PossConcat
            var after = m.Index + m.Length;
            if (after < content.Length)
            {
                var rest = content[after..Math.Min(content.Length, after + 8)].TrimStart();
                if (rest.StartsWith("+", StringComparison.Ordinal))
                    return m.Value; // leave complex chains
            }
            local++;
            var pre = m.Groups["pre"].Value;
            return $"\"{pre}=subject.poss:{word}=\".StartReplace().SetSubject({recv}).ToString()";
        });
        edits += local;
        return next;
    }

    static bool TryStringLit(CallArgParser.Arg a, out string lit)
    {
        lit = "";
        var e = a.Expression.Trim();
        if (e.Length < 2 || e[0] != '"') return false;
        var i = 1;
        var sb = new StringBuilder();
        while (i < e.Length)
        {
            if (e[i] == '\\' && i + 1 < e.Length)
            {
                sb.Append(e[i + 1]);
                i += 2;
                continue;
            }
            if (e[i] == '"')
            {
                if (i != e.Length - 1) return false;
                lit = sb.ToString();
                return true;
            }
            sb.Append(e[i]);
            i++;
        }
        return false;
    }

    /// <summary>Accept a literal or a nearby local initialized from one.</summary>
    static bool TryStringValue(
        string content, CallArgParser.Arg arg, int callIndex, out string value)
    {
        if (TryStringLit(arg, out value))
            return true;

        var name = arg.Expression.Trim();
        if (!Regex.IsMatch(name, @"^[A-Za-z_]\w*$"))
            return false;
        var start = Math.Max(0, callIndex - 800);
        var window = content[start..callIndex];
        var declaration = new Regex(
            @"\b(?:string|var)\s+" + Regex.Escape(name) +
            @"\s*=\s*(?<literal>""(?:[^""\\]|\\.)*"")\s*;",
            RegexOptions.Compiled).Matches(window).Cast<Match>().LastOrDefault();
        if (declaration is null)
            return false;

        var afterDeclaration = window[(declaration.Index + declaration.Length)..];
        if (afterDeclaration.IndexOf('}') >= 0 ||
            Regex.IsMatch(afterDeclaration, @"\b" + Regex.Escape(name) + @"\s*="))
            return false;
        return TryStringLit(new CallArgParser.Arg(null, declaration.Groups["literal"].Value), out value);
    }

    static string RemoveNowUnusedMessageLocals(string content, ref int edits)
    {
        var rx = new Regex(
            @"(?m)^[ \t]*(?:string|var)\s+(?<name>(?:verb|extra|termi(?:p|pun)?|preposition)[A-Za-z0-9_]*)\s*=\s*""(?:[^""\\]|\\.)*""\s*;[ \t]*(?<eol>\r?\n|$)",
            RegexOptions.Compiled | RegexOptions.IgnoreCase);
        var local = 0;
        var next = rx.Replace(content, m =>
        {
            var name = m.Groups["name"].Value;
            var declarations = Regex.Matches(content,
                @"\b(?:string|var)\s+" + Regex.Escape(name) +
                @"\s*=\s*""(?:[^""\\]|\\.)*""\s*;").Count;
            if (Regex.Matches(content, @"\b" + Regex.Escape(name) + @"\b").Count != declarations)
                return m.Value;
            local++;
            return m.Groups["eol"].Value;
        });
        edits += local;
        return next;
    }

    static bool IsSafeToken(string verb) =>
        Regex.IsMatch(verb, @"^[A-Za-z][\w\-]*$");

    static bool IsSafeVerb(string verb) =>
        verb.Length > 0 && char.IsLetter(verb[0]) &&
        verb.All(c => char.IsLetterOrDigit(c) || c is ' ' or '_' or '-' or '\'');

    static bool TryColorChar(string value, out char color)
    {
        color = default;
        if (value.Length == 1)
        {
            color = value[0];
            return true;
        }
        if (value.Length == 2 && value[0] == '&')
        {
            color = value[1];
            return true;
        }
        return false;
    }

    static string EscapeCharLiteral(char value) => value switch
    {
        '\\' => "\\\\",
        '\'' => "\\'",
        '\n' => "\\n",
        '\r' => "\\r",
        '\t' => "\\t",
        _ => value.ToString(),
    };

    static bool IsIgnorableDidXPositional(string expr)
    {
        if (string.IsNullOrWhiteSpace(expr)) return false;
        var t = expr.Trim();
        if (t is "null" or "true" or "false" or "this") return true;
        if (t is "this.ParentObject" or "ParentObject") return true;
        if (t.Length >= 2 && t[0] == '"' && t[^1] == '"' && t.Length <= 6)
            return true; // "&R", "", "!"
        return false;
    }

    static string FixPronounNameConcat(string content, ref int edits)
    {
        // After pronoun rewrite: "=object.The=".StartReplace().SetObject(X).ToString() + X.DisplayName
        // → "=object.The.name=".StartReplace().SetObject(X).ToString()
        var rx = new Regex(
            @"""=object\.(?<art>The|the)=""\.StartReplace\(\)\.SetObject\((?<recv>[^)]+)\)\.ToString\(\)\s*\+\s*\k<recv>\.(?:DisplayNameOnly(?:Direct)?|DisplayName|ShortDisplayName(?:WithoutTitles)?)\b",
            RegexOptions.Compiled);
        var local = 0;
        var next = rx.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index))
                return m.Value;
            local++;
            var art = m.Groups["art"].Value;
            var recv = m.Groups["recv"].Value;
            return $"\"=object.{art}.name=\".StartReplace().SetObject({recv}).ToString()";
        });
        edits += local;
        return next;
    }

    static string FixTargetSelfConfirm(string content, ref int edits)
    {
        if (content.IndexOf(".itself", StringComparison.Ordinal) < 0 ||
            content.IndexOf("ShowYesNoCancel", StringComparison.Ordinal) < 0)
            return content;

        var rx = new Regex(
            @"Popup\.ShowYesNoCancel\s*\(\s*""Are you sure you want to target ""\s*\+\s*(?<recv>[\w\.]+)\.itself\s*\+\s*""\?""\s*,[^;]{0,400}?\)\s*!=\s*DialogResult\.Yes",
            RegexOptions.Compiled);
        var local = 0;
        var next = rx.Replace(content, m =>
        {
            if (HitFilter.IsInsideComment(content, m.Index))
                return m.Value;
            var recv = m.Groups["recv"].Value;
            var component = InferTargetSelfComponent(recv);
            local++;
            return $"!{component}.TargetSelfConfirm()";
        });
        edits += local;
        return next;
    }

    static string InferTargetSelfComponent(string parentObjectRecv)
    {
        if (parentObjectRecv == "ParentObject" || parentObjectRecv == "this.ParentObject")
            return "this";
        const string suffix = ".ParentObject";
        if (parentObjectRecv.EndsWith(suffix, StringComparison.Ordinal))
            return parentObjectRecv[..^suffix.Length];
        return parentObjectRecv;
    }

    static string FixSimpleDidXToY(string content, ref int edits)
    {
        var callRx = new Regex(
            @"(?<![A-Za-z0-9_])(?:(?:this|base)\.)?(?:IComponent\s*<\s*GameObject\s*>\s*\.)?DidXToY\s*(?<paren>\()",
            RegexOptions.Compiled);
        var sb = new StringBuilder(content.Length + 64);
        var last = 0;
        var localEdits = 0;

        foreach (Match m in callRx.Matches(content))
        {
            if (HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            var open = m.Groups["paren"].Index;
            if (!CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Count < 2 ||
                !TryStringValue(content, args[0], m.Index, out var verb) || !IsSafeVerb(verb))
                continue;
            var prep = "";
            var objectIndex = 1;
            var obj = args[objectIndex].Expression.Trim();
            if (!IsSafeReceiver(obj) && args.Count >= 3 &&
                TryStringValue(content, args[1], m.Index, out prep))
            {
                objectIndex = 2;
                obj = args[objectIndex].Expression.Trim();
            }
            if (!IsSafeReceiver(obj))
                continue;
            var extra = "";
            var endMark = "";
            // DidXToY forwards to Messaging.XDidYToZ: EndMark ?? ".".
            var endMarkGiven = false;
            string? colorGood = null;
            string? colorBad = null;
            var fromDialog = false;
            var ok = true;
            for (var i = objectIndex + 1; i < args.Count; i++)
            {
                var a = args[i];
                if (a.Name is not null)
                {
                    switch (a.Name)
                    {
                        case "FromDialog": fromDialog = a.Expression.Trim() == "true"; break;
                        case "ColorAsGoodFor": colorGood = a.Expression.Trim(); break;
                        case "ColorAsBadFor": colorBad = a.Expression.Trim(); break;
                        case "PossessiveObject":
                        case "UseFullNames":
                        case "IndefiniteSubject":
                        case "DescribeSubjectDirection":
                        case "DescribeSubjectDirectionLate":
                        case "AlwaysVisible":
                            break;
                        default: ok = false; break;
                    }
                    if (!ok) break;
                    continue;
                }
                var expr = a.Expression.Trim();
                if (expr is "null" or "true" or "false" || IsSafeReceiver(expr))
                    continue;
                if (TryStringValue(content, a, m.Index, out var lit))
                {
                    if (lit.Length <= 3 && IsPunctuationEndMark(lit))
                    {
                        endMark = lit;
                        endMarkGiven = true;
                    }
                    else if (extra.Length == 0)
                        extra = " " + lit;
                    else
                        ok = false;
                    if (!ok) break;
                    continue;
                }
                ok = false;
                break;
            }
            if (!ok) continue;

            var identIndex = CallIdentIndex(m, "DidXToY");
            var replaceStart = Math.Min(m.Index, DottedReceiverStart(content, identIndex));
            var subject = InferDidXSubject(content, m.Index, ReceiverChain(content, replaceStart, identIndex));
            sb.Append(content, last, replaceStart - last);
            sb.Append("\"=subject.Does:").Append(verb)
                .Append("=");
            if (prep.Length > 0) sb.Append(' ').Append(prep);
            sb.Append(" =object.the.name=").Append(extra).Append(endMarkGiven ? endMark : ".")
                .Append("\".StartReplace().SetSubject(")
                .Append(subject).Append(").SetObject(").Append(obj).Append(')');
            var emitArgs = new List<string>();
            if (fromDialog) emitArgs.Add("FromDialog: true");
            if (colorGood is not null) emitArgs.Add("ColorAsGoodFor: " + colorGood);
            if (colorBad is not null) emitArgs.Add("ColorAsBadFor: " + colorBad);
            sb.Append(emitArgs.Count == 0
                ? ".EmitMessage()"
                : ".EmitMessage(" + string.Join(", ", emitArgs) + ")");
            last = close + 1;
            localEdits++;
        }

        if (localEdits == 0) return content;
        edits += localEdits;
        sb.Append(content, last, content.Length - last);
        return sb.ToString();
    }
}
