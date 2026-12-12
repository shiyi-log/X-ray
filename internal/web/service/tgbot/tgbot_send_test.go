package tgbot

import (
	"errors"
	"strings"
	"testing"

	"github.com/mhsanaei/3x-ui/v3/internal/logger"

	tu "github.com/mymmrac/telego/telegoutil"
)

func TestIsTelegramNotModifiedError(t *testing.T) {
	tests := []struct {
		name string
		err  error
		want bool
	}{
		{"nil error", nil, false},
		{"not modified", errors.New("Bad Request: message is not modified"), true},
		{"No fields to modify", errors.New("Bad Request: No fields to modify"), true},
		{"unrelated error", errors.New("Bad Request: message to edit not found"), false},
		{"network error", errors.New("connection reset"), false},
		{"empty string", errors.New(""), false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got := isTelegramNotModifiedError(tt.err)
			if got != tt.want {
				t.Errorf("isTelegramNotModifiedError(%v) = %v, want %v", tt.err, got, tt.want)
			}
		})
	}
}

// telego.NewBot rejects any token that does not match `^\d+:[\w-]{35}$`.
var testBotToken = "123456:" + strings.Repeat("a", 35)

func TestEditMessageTgBotSkipsNotModified(t *testing.T) {
	assertTelegramNoOpEdit(t, "editMessageText", func(tb *Tgbot) {
		tb.editMessageTgBot(123, 456, "<b>hello</b>")
	})
}

func TestEditMessageCallbackTgBotSkipsNotModified(t *testing.T) {
	assertTelegramNoOpEdit(t, "editMessageReplyMarkup", func(tb *Tgbot) {
		kb := tu.InlineKeyboard(tu.InlineKeyboardRow(
			tu.InlineKeyboardButton("btn").WithCallbackData("test"),
		))
		tb.editMessageCallbackTgBot(123, 456, kb)
	})
}

func assertTelegramNoOpEdit(t *testing.T, method string, edit func(*Tgbot)) {
	t.Helper()
	description := "Bad Request: message is not modified: " + method
	mock, calls := staleButtonServer(t, map[string]any{
		method: map[string]any{"ok": false, "error_code": 400, "description": description},
	})
	t.Cleanup(mock.Close)
	swapTestBot(t, mock.URL)

	edit(&Tgbot{})

	if got := calls(method); got != 1 {
		t.Fatalf("Telegram API %s called %d times, want 1", method, got)
	}
	// 日志缓冲区由整个进程共享，只核对本次模拟调用返回的错误。
	for _, entry := range logger.GetLogs(100, "warning") {
		if strings.Contains(entry, description) {
			t.Errorf("Telegram API %s logged the no-op edit as a warning", method)
		}
	}
}

func TestPageMessageSplitsLinkListWithoutBlankLines(t *testing.T) {
	var message strings.Builder
	message.WriteString("Individual links:\r\n")
	for range 50 {
		message.WriteString("<code>vless://" + strings.Repeat("a", 300) + "</code>\r\n")
	}

	pages := pageMessage(message.String(), telegramPageLimit)
	if len(pages) < 2 {
		t.Fatalf("pageMessage() returned %d page, want multiple", len(pages))
	}

	links := 0
	for index, page := range pages {
		if len(page) > telegramPageLimit {
			t.Errorf("page %d has %d bytes, want at most %d", index, len(page), telegramPageLimit)
		}
		openingTags := strings.Count(page, "<code>")
		closingTags := strings.Count(page, "</code>")
		if openingTags != closingTags {
			t.Errorf("page %d has %d opening tags and %d closing tags", index, openingTags, closingTags)
		}
		links += openingTags
	}
	if links != 50 {
		t.Errorf("pages contain %d links, want 50", links)
	}
}
