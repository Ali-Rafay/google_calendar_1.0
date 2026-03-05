// NYC Real Estate Finder - Chatbot JavaScript

// Generate session ID
const sessionId = 'session_' + Math.random().toString(36).substr(2, 9);

// DOM Elements
const chatForm       = document.getElementById('chatForm');
const userInput      = document.getElementById('userInput');
const sendBtn        = document.getElementById('sendBtn');
const resetBtn       = document.getElementById('resetBtn');
const chatMessages   = document.getElementById('chatMessages');
const typingIndicator = document.getElementById('typingIndicator');
const queryButtons   = document.querySelectorAll('.query-btn');

// Add message to chat
function addMessage(content, isUser = false) {
    const messageDiv = document.createElement('div');
    messageDiv.className = `message ${isUser ? 'user-message' : 'bot-message'}`;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'message-content';

    // Format the content (support markdown-like formatting)
    // Strip any __TOKEN__|... lines before displaying
    const cleanContent = content.replace(/__BOOK_SLOT__\|.*|__BOOK_ASAP__\|.*|__CANCEL_CONFIRM__/g, '').trim();
    contentDiv.innerHTML = formatMessage(cleanContent);

    messageDiv.appendChild(contentDiv);
    chatMessages.appendChild(messageDiv);

    // Scroll to bottom
    chatMessages.scrollTop = chatMessages.scrollHeight;
}

// Format message content
function formatMessage(text) {
    // Convert **bold** to <strong>
    text = text.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');

    // Convert bullet points
    text = text.replace(/^- (.+)$/gm, '<li>$1</li>');

    // Wrap lists in ul tags
    text = text.replace(/(<li>.*<\/li>\n?)+/g, '<ul>$&</ul>');

    // Convert line breaks to <br> but not within lists
    text = text.split('\n').map(line => {
        if (line.trim().startsWith('<li>') || line.trim().startsWith('</ul>') || line.trim().startsWith('<ul>')) {
            return line;
        }
        return line ? `<p>${line}</p>` : '';
    }).join('');

    // Clean up empty paragraphs
    text = text.replace(/<p><\/p>/g, '');

    return text;
}

// Show typing indicator
function showTyping() {
    typingIndicator.style.display = 'flex';
    chatMessages.scrollTop = chatMessages.scrollHeight;
}

// Hide typing indicator
function hideTyping() {
    typingIndicator.style.display = 'none';
}

// Disable input during processing
function setLoading(loading) {
    userInput.disabled = loading;
    sendBtn.disabled   = loading;

    if (loading) {
        sendBtn.innerHTML = '<span>⏳ Thinking...</span>';
        showTyping();
    } else {
        sendBtn.innerHTML = '<span>Send</span>';
        hideTyping();
    }
}

// Send message to chatbot
async function sendMessage(message) {
    if (!message.trim()) return;

    // Add user message to chat
    addMessage(message, true);

    // Clear input
    userInput.value = '';

    // Show loading state
    setLoading(true);

    try {
        const response = await fetch('/api/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message: message, session_id: sessionId })
        });

        if (!response.ok) {
            throw new Error('Network response was not ok');
        }

        const data = await response.json();

        // Handle bot response and property results
        if (data.type === "properties" && data.results.length > 0) {
            data.results.forEach(property => {
                addMessage(
                    `🏠 Address: ${property.address}\nPrice: $${property.price}\nBeds: ${property.beds} | Baths: ${property.baths}\nNeighborhood: ${property.neighborhood}`,
                    false
                );
            });
        } else if (data.type === "properties" && data.results.length === 0) {
            addMessage("No properties found matching your criteria.", false);
        } else {
            // Normal AI chatbot reply
            addMessage(data.response, false);
        }

        // ---------------------------------------------------------------- //
        //  CALENDAR: render action buttons for booking / cancellation       //
        // ---------------------------------------------------------------- //
        const resp = data.response || "";

        if (resp.includes("__BOOK_SLOT__") || resp.includes("__BOOK_ASAP__")) {
            const tokenKey   = resp.includes("__BOOK_SLOT__") ? "__BOOK_SLOT__" : "__BOOK_ASAP__";
            const tokenIndex = resp.lastIndexOf(tokenKey);
            const tokenLine  = resp.substring(tokenIndex);
            const parts      = tokenLine.split("|");
            const propId     = parts[1];
            const address    = parts[2];
            const date       = parts[3];
            const startHour  = parseInt(parts[4]);
            const endHour    = parseInt(parts[5]);

            const btn = document.createElement("button");
            btn.className       = "query-btn";
            btn.style.marginTop = "8px";
            btn.innerText       = "✅ Confirm Booking";
            btn.onclick = async () => {
                btn.disabled  = true;
                btn.innerText = "⏳ Booking...";
                try {
                    const r = await fetch("/api/calendar/book", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            property_id: propId,
                            address:     address,
                            date:        date,
                            start_hour:  startHour,
                            end_hour:    endHour
                        })
                    });
                    const d = await r.json();
                    addMessage(d.message || d.error || "Booking failed.", false);
                } catch (err) {
                    addMessage("⚠️ Network error while booking. Please try again.", false);
                } finally {
                    btn.remove();
                }
            };
            chatMessages.appendChild(btn);
            chatMessages.scrollTop = chatMessages.scrollHeight;
        }

        if (resp.includes("__CANCEL_CONFIRM__")) {
            const btn = document.createElement("button");
            btn.className        = "query-btn";
            btn.style.marginTop  = "8px";
            btn.style.background = "#f44336";
            btn.style.color      = "white";
            btn.style.border     = "none";
            btn.innerText        = "🗑️ Confirm Cancellation";
            btn.onclick = async () => {
                btn.disabled  = true;
                btn.innerText = "⏳ Cancelling...";
                try {
                    const r = await fetch("/api/calendar/cancel", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({})
                    });
                    const d = await r.json();
                    addMessage(d.message || d.error || "Cancellation failed.", false);
                } catch (err) {
                    addMessage("⚠️ Network error while cancelling. Please try again.", false);
                } finally {
                    btn.remove();
                }
            };
            chatMessages.appendChild(btn);
            chatMessages.scrollTop = chatMessages.scrollHeight;
        }
        // ---------------------------------------------------------------- //

    } catch (error) {
        console.error('Error:', error);
        addMessage('Sorry, I encountered an error. Please try again.', false);
    } finally {
        setLoading(false);
        userInput.focus();
    }
}

// Reset conversation
async function resetConversation() {
    if (!confirm('Are you sure you want to reset the conversation?')) {
        return;
    }

    try {
        await fetch('/api/chat/reset', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: sessionId })
        });

        // Clear chat messages except welcome message
        chatMessages.innerHTML = `
            <div class="message bot-message">
                <div class="message-content">
                    <p>👋 Hello! I'm your AI Real Estate Assistant.</p>
                    <p>I can help you find the perfect property in NYC based on:</p>
                    <ul>
                        <li>💰 Your budget and price range</li>
                        <li>🛏️ Number of bedrooms and bathrooms</li>
                        <li>📍 Preferred borough or neighborhood</li>
                        <li>🏫 Schools, hospitals, and transit nearby</li>
                        <li>🛡️ Safety and crime statistics</li>
                    </ul>
                    <p><strong>What are you looking for today?</strong></p>
                </div>
            </div>
        `;

    } catch (error) {
        console.error('Error resetting conversation:', error);
        alert('Failed to reset conversation. Please refresh the page.');
    }
}

// Event Listeners

// Form submission
chatForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const message = userInput.value.trim();
    if (message) {
        sendMessage(message);
    }
});

// Reset button
resetBtn.addEventListener('click', resetConversation);

// Example query buttons
queryButtons.forEach(button => {
    button.addEventListener('click', () => {
        const query = button.getAttribute('data-query');
        userInput.value = query;
        sendMessage(query);
    });
});

// Auto-focus input on load
userInput.focus();

// Enter key in input (already handled by form submit, but explicitly for clarity)
userInput.addEventListener('keypress', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        chatForm.dispatchEvent(new Event('submit'));
    }
});

// Scroll to bottom on new messages (observer pattern)
const observer = new MutationObserver(() => {
    chatMessages.scrollTop = chatMessages.scrollHeight;
});

observer.observe(chatMessages, {
    childList: true,
    subtree: true
});

console.log('🤖 Chatbot initialized with session:', sessionId);