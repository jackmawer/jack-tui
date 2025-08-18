from textual.app import App, ComposeResult
from textual.events import Key
from textual.containers import Container, Horizontal, Vertical, Center
from textual.widgets import Header, Footer, Label, Button
import pyfiglet

class MyApp(App[str]):
    TITLE = "Jack M"
    SUB_TITLE = "Home"
    #CSS_PATH = "question02.tcss"
    CSS = """
    Screen {
        align: center middle;
    }
    
    #root {
        align: center middle;
        text-align: center;
        padding: 1 2;
    }

    Label {
        width: 100%;
        text-align: center;
    }

    Label#intro {
        color: lightgreen;
        text-style: bold;
        padding-bottom: -3;
    }
    Label#subtitle {
        color: gray;
        text-style: italic;
        padding-bottom: 1;
    }

    Vertical Horizontal {
        /* Allow horizontals to be nested in vertical without taking up all the screen space */
        height: auto;
    }
    """

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="root"):
            yield Label(pyfiglet.figlet_format("Jack M", font="roman"), id="intro")
            yield Label("(he/they)", id="subtitle")
            yield Label("📜 BSc (Hons) Computing Science", id="degree")
            yield Label("📍 Hertfordshire, UK", id="location")
            #with Horizontal():
            #    for x in range(1,6):
            #        yield Button(str(x))
        yield Footer()

    def on_mount(self) -> None:
        self.theme = "gruvbox"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        raise Exception("BAM")

if __name__ == "__main__":
    app = MyApp()
    app.run()
